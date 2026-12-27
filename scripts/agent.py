"""Local queue with optional, separately authorized delivery to a private shelf."""
import argparse
import getpass
from collections import Counter
import json
import os
from pathlib import Path
import sys

import installation
import plans as p
import scheduler
import sources
import timing


def preflight():
    installation.compatible()
    installation.browser()
    return installation.model()


def disable():
    # Fence each active worker before touching the scheduler. A crash during
    # cleanup leaves a paused ledger that is safe to reconcile on the next run.
    results = []
    if p.HOME.exists():
        for entry in sorted(p.HOME.iterdir()):
            if not entry.is_dir() or (len(entry.name) != 32 and not (entry / 'plan.json').exists()):
                continue
            try:
                folder = p.plan_dir(entry)
                with p.edit(folder) as data:
                    if data['state'] == 'active':
                        halt(data, False)
                with p.edit(folder) as data:
                    if data['state'] == 'active':
                        raise RuntimeError('计划已重新启动')
                    if os.name == 'nt' or data['registered'] or data.get('registering'):
                        if scheduler.remove(folder)['registered']:
                            raise RuntimeError('未注销任务')
                        data.update(registered=False, registering=False, next=None)
                with p.lock(folder / 'run.lock'):
                    results.append(dict(id=entry.name, state=data['state']))
            except Exception as exc:
                results.append(dict(id=entry.name, error=str(exc)[:200]))
    return dict(stopped=all('error' not in row for row in results), plans=results)


def activate(folder):
    cli = preflight()
    with p.edit(folder) as data:
        if data['state'] not in ('draft', 'paused'):
            raise ValueError('仅可启动草稿或恢复已暂停的计划')
        target = data.get('timing', {}).get('target', 'start')
        if target != 'start' and not (data.get('room') or target == 'private' and data.get('site')):
            raise ValueError('定点上架需先绑定对应远端目标')
        if not data['jobs'] and not data.get('continuous'):
            raise ValueError('无可用书源，请核对候选范围')
        if data.get('room'):
            import room_client as room
            room.status(folder, data, active=True, syncing=bool(data.get('dynamic')), capacity=not any(map(room.pending, data['jobs'])))
        if data['registered'] or data.get('registering'):
            scheduler.remove(folder)
            data.update(registered=False, registering=False, next=None)
        poll = 'timing' in data and (data['at'] or data['timing']['mode'] != 'once')
        if data['at'] or poll:
            # If registration or the final save is interrupted, the next start/cancel
            # reconciles our own task before doing anything else.
            data['registering'] = True
            p.save(folder, data)
            result = (scheduler.register(folder, '00:00', poll=True) if poll else
                      scheduler.register(folder, data['at'], data['day']))
            if not result.get('registered') or not result.get('next'):
                if result.get('registered'):
                    scheduler.remove(folder)
                raise RuntimeError('无法确认下次触发时间，计划未启动')
            data['registered'] = True
            data['registering'] = False
            data['next'] = result['next']
        data.update(cli=cli, state='active', epoch=data['epoch']+1)
        p.event(data, 'authorized')
    if not data['at'] and not poll:
        tick(folder)


def change(folder, at, day, calls):
    """Change a stopped plan without granting new authorization."""
    with p.edit(folder) as data:
        if data['state'] not in ('draft', 'paused', 'attention'):
            raise ValueError('修改计划前请暂停')
        if 'timing' in data and (at is not None or day):
            raise ValueError('通用计划修改时间请另建草稿，重新核对时区与上架授权')
        if at is not None:
            if day and len(data['jobs']) != 1:
                raise ValueError('一次定时任务仅支持单本')
            if at == 'now':
                if len(data['jobs']) != 1 or day:
                    raise ValueError('立即运行仅支持单本')
                data.update(at=None, day=None)
            else:
                p.check_time(at, day)
                data.update(at=at, day=day)
        elif day:
            raise ValueError('指定日期还需要时间')
        if calls is not None:
            if calls < 1:
                raise ValueError('每天调用上限至少为 1')
            data['calls'] = calls
        p.event(data, 'changed', at=data['at'], day=data['day'], calls=data['calls'])


def cleanup(folder):
    with p.edit(folder) as data:
        if (data['registered'] or data.get('registering')) and data['state'] != 'active':
            scheduler.remove(folder)
            data.update(registered=False, registering=False, next=None)


def halt(data, cancel):
    data.update(state='cancelled' if cancel else 'paused', epoch=data['epoch']+1)
    for job in data['jobs']:
        if cancel and job['state'] not in ('done', 'skipped'):
            job['state'] = 'cancelled'
        elif job['state'] == 'running':
            job['state'] = 'continuing'
    p.event(data, data['state'])


def stop(folder, cancel=False):
    with p.edit(folder) as data:
        if data['state'] not in ('complete', 'cancelled'):
            if not cancel and data['state'] not in ('active', 'paused'):
                raise ValueError('只有运行中的计划可暂停')
            halt(data, cancel)
    cleanup(folder)


def resolve(folder, number, skip):
    with p.edit(folder) as data:
        if data['state'] in ('cancelled', 'complete', 'draft') or not 1 <= number <= len(data['jobs']):
            raise ValueError('计划状态或序号无效')
        job = data['jobs'][number-1]
        if job.get('missing') and not skip:
            raise ValueError('待补书请使用 supply')
        if job['state'] not in ('blocked', 'continuing') and not (skip and job['state'] == 'queued'):
            raise ValueError('只能重试待处理项或跳过未开始及待处理项')
        if not skip and any(x['state'] in ('running', 'continuing') and x != job for x in data['jobs']):
            raise ValueError('请先处理在途书籍')
        job['state'] = 'skipped' if skip else 'queued'
        resume = ('slot_day' in job if 'timing' in data else
                  not data['at'] or data['last_day'] == job.get('started', '')[:10])
        if not skip and resume:
            job.pop('budget_day', None)
            job['state'] = 'continuing'
        p.event(data, 'skip' if skip else 'retry', number=number)
        if data['state'] == 'attention':
            data['state'] = 'paused'
        p.settle(data)
    cleanup(folder)


def make(source, work, book_id, guard):
    installation.compatible()
    import production
    import reader_check
    # Keep implicit Windows executable lookup (including pdftotext) out of the input directory.
    previous = Path.cwd()
    try:
        os.chdir(Path(__file__).resolve().parent)
        return production.produce(source, work, book_id, guard, reader_check.verify)
    finally:
        os.chdir(previous)


def dispatch(folder, number=None):
    data = p.read(folder)
    for job in data['jobs']:
        if p.needs_delivery(job) and number in (None, job['number']):
            if not timing.due(data, job, p.clock(), 'private'):
                raise ValueError('未到私人上架时间')
    if 'site' in data:
        import private_site
        private_site.deliver(folder, number)
    else:
        import room_client
        room_client.push(folder, number)


def scheduled(folder, plan):
    for job in plan['jobs']:
        for field, stage in (('remote', 'private'), ('sharing', 'public')):
            if job.get(field, {}).get('state') != 'scheduled':
                continue
            n = job['number']
            with p.edit(folder) as data:
                if data['state'] != 'active' or data['epoch'] != plan['epoch']:
                    return True
                if not timing.due(data, data['jobs'][n-1], p.clock(), stage):
                    return True
            if stage == 'private':
                dispatch(folder, n)
            else:
                import sharing
                sharing.process(folder, n, retry=True, automatic=True)
            return True
    return False


def tick(folder):
    with p.lock(folder / 'run.lock'):
        try:
            _tick(folder)
        finally:
            cleanup(folder)


def _tick(folder):
    with p.edit(folder) as plan:
        if plan['state'] != 'active':
            return
        now = p.clock()
        until = plan.get('timing', {}).get('until')
        if until and timing.today(plan, now) > until:
            plan['state'] = 'attention'
            p.event(plan, 'schedule_ended')
            return
        if plan.get('continuous'):
            sources.refresh(plan, folder, now)
    with timing.slot(folder, plan):
        if plan.get('dynamic') and plan.get('room'):
            import room_client
            room_client.sync_sources(folder)
        if scheduled(folder, plan):
            return
        with p.edit(folder) as data:
            if not timing.ready(data, p.clock()):
                return
            first = next((j for j in data['jobs'] if j['state'] not in ('done', 'skipped')), None)
            if data.get('strict') and first and first['state'] == 'blocked':
                data['state'] = 'attention'
                return
            if not any(j['state'] in ('queued', 'continuing', 'running') for j in data['jobs']):
                p.settle(data)
                return
        if plan.get('site') and any(map(p.needs_delivery, plan['jobs'])):
            raise ValueError('私站投递待核对，请先 push')
        with p.lock(folder / 'state.lock', 30):
            plan = p.read(folder)
        if plan.get('room') and plan['state'] == 'active':
            import room_client as room
            try:
                if any(map(room.pending, plan['jobs'])):
                    raise ValueError('有未确认的私人投递，请先用 push 核对并补投')
                room.status(folder, plan, active=True, capacity=True)
            except Exception as exc:
                with p.edit(folder) as current:
                    if current['epoch'] == plan['epoch']:
                        current['room_error'] = str(exc)[:200]
                        p.event(current, 'room_unavailable', error=current['room_error'])
                raise
        with p.edit(folder) as data:
            if data['epoch'] != plan['epoch']:
                return
            data.pop('room_error', None)
            job = timing.choose(data, p.clock())
            if not job:
                return
            number = job['number']
            guard = p.Guard(folder, data['epoch'], number)
            guard.source_sha = job['sha']
        work = folder / 'jobs' / str(number)
        try:
            work.mkdir(parents=True, exist_ok=True)
            source = p.snapshot(data, job, work)
            cli = Path(data['cli'])
            if not cli.is_file():
                raise RuntimeError('Codex 路径已变化，请暂停后恢复计划')
            guard.cli = str(cli)
            guard()
            result = make(source, work, f"ga-{folder.name}-{number}", guard)
            if (not result.get('source_checked') or result.get('source_sha256') != job['sha']
                    or result.get('book_id') != f"ga-{folder.name}-{number}"):
                raise ValueError('来源验收未通过')
            with p.edit(folder) as current:
                item = guard.check(current)
                p.deliver(folder, item, work, result)
                item['receipt'] = {key: result[key] for key in
                    ('book_id', 'source_checked', 'includes_source', 'chapters', 'lessons',
                     'warnings', 'verification') if key in result}
                current['last_day'] = max(current['last_day'], timing.today(current, p.clock()))
                p.event(current, 'delivered', number=number)
                if current.get('room') or current.get('site'):
                    ready = timing.due(current, item, p.clock(), 'private')
                    item['remote'] = {'state': 'pending' if ready else 'scheduled'}
                else:
                    p.settle(current)
        except p.Stopped:
            return
        except Exception as exc:
            with p.edit(folder) as current:
                if current['epoch'] != guard.epoch:
                    return
                item = guard.check(current)
                message = str(exc) if isinstance(exc, (p.InputChanged, p.Limit, ValueError,
                                                        RuntimeError, TimeoutError)) else type(exc).__name__
                item.update(state='blocked', error=message[:300])
                if isinstance(exc, p.Limit) and (data['at'] or data.get('registered')) and not data['day']:
                    item['state'] = 'continuing'
                    item['budget_day'] = timing.today(data, p.clock())
                p.event(current, item['state'], number=number, error=item['error'])
                p.settle(current)
            raise
        if (data.get('room') or data.get('site')) and ready:
            dispatch(folder, number)


def report(folder, detailed=True):
    with p.lock(folder / 'state.lock', 30):
        data = p.read(folder)
    data['counts'] = dict(Counter(job['state'] for job in data['jobs']))
    data['remote_counts'] = dict(Counter(job['remote']['state'] for job in data['jobs'] if 'remote' in job))
    data['sharing_counts'] = dict(Counter(job['sharing']['state'] for job in data['jobs'] if 'sharing' in job))
    data['plan_dir'] = str(folder)
    if not detailed:
        return {key: data[key] for key in ('id', 'root', 'state', 'at', 'day', 'counts', 'remote_counts', 'sharing_counts')}
    if data['registered']:
        try:
            data['scheduler'] = scheduler.status(folder)
            data['next'] = data['scheduler']['next']
        except Exception:
            data['next'] = None
            data['scheduler'] = {'error': '无法核实任务注册，请检查任务计划程序'}
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    create = sub.add_parser('create')
    create.add_argument('source')
    create.add_argument('--at')
    create.add_argument('--day')
    create.add_argument('--calls', type=int, default=20)
    sub.add_parser('list')
    sub.add_parser('disable', help='暂停本机全部运行中计划并注销触发器')
    doctor = sub.add_parser('doctor', help='检查本机安装与可选能力')
    doctor.add_argument('--check-network', action='store_true', help='请求公共书源 HEAD')
    doctor.add_argument('--check-scheduler', action='store_true', help='创建并注销临时任务')
    sub.add_parser('plan').add_argument('config', type=Path)
    supply = sub.add_parser('supply')
    supply.add_argument('plan')
    supply.add_argument('number', type=int)
    supply.add_argument('source', type=Path)
    sharing_cmd = sub.add_parser('sharing')
    sharing_cmd.add_argument('plan')
    sharing_cmd.add_argument('number', nargs='?', type=int)
    sharing_cmd.add_argument('--retry', action='store_true')
    for cmd in ('show', 'start', 'pause', 'cancel', 'tick', 'retry', 'skip', 'change', 'pair', 'room', 'push'):
        op = sub.add_parser(cmd)
        op.add_argument('plan')
        if cmd == 'start':
            op.add_argument('--allow-model', action='store_true', required=True)
        if cmd == 'change':
            op.add_argument('--at')
            op.add_argument('--day')
            op.add_argument('--calls', type=int)
        if cmd in ('skip', 'retry'):
            op.add_argument('number', type=int)
        if cmd == 'pair':
            op.add_argument('--url', required=True)
            op.add_argument('--device', default='本机')
            op.add_argument('--include-source', action='store_true')
            op.add_argument('--code-file', type=Path)
            op.add_argument('--replace', action='store_true')
            op.add_argument('--dev-local', action='store_true')
        if cmd == 'push':
            op.add_argument('number', nargs='?', type=int)
    args = parser.parse_args()
    if args.cmd == 'doctor':
        return installation.doctor(args.check_network, args.check_scheduler)
    if args.cmd == 'disable':
        return disable()
    if args.cmd == 'list':
        rows = []
        for path in p.HOME.glob('*/plan.json'):
            try:
                rows.append(report(p.plan_dir(path.parent), False))
            except (OSError, ValueError, KeyError, TypeError, p.Busy):
                rows.append(dict(id=path.parent.name, state='unavailable', error='无法读取，请核对设备和计划账本'))
        return rows
    if args.cmd == 'create':
        return report(p.create(args.source, args.at, args.day, args.calls))
    if args.cmd == 'plan':
        return report(p.configure(json.loads(args.config.read_text(encoding='utf-8-sig'))))
    folder = p.plan_dir(args.plan)
    if args.cmd == 'supply':
        with p.lock(folder / 'run.lock'), p.edit(folder) as data:
            sources.supply(data, folder, args.number, args.source)
            if data['state'] == 'attention':
                data['state'] = 'paused'
        return report(folder)
    if args.cmd == 'sharing':
        import sharing
        with p.lock(folder / 'run.lock'):
            sharing.process(folder, args.number, retry=args.retry)
    elif args.cmd in ('pair', 'room', 'push'):
        import room_client as room
        if args.cmd == 'pair':
            code = (args.code_file.read_text(encoding='utf-8-sig') if args.code_file
                    else getpass.getpass('书屋一次性配对码：'))
            room.pair(folder, args.url, code, args.device, args.include_source, args.dev_local, args.replace)
        elif args.cmd == 'room':
            return room.status(folder, report(folder))
        else:
            with p.lock(folder / 'run.lock'):
                dispatch(folder, args.number)
    elif args.cmd == 'start':
        activate(folder)
    elif args.cmd == 'change':
        change(folder, args.at, args.day, args.calls)
    elif args.cmd == 'tick':
        tick(folder)
    elif args.cmd in ('pause', 'cancel'):
        stop(folder, args.cmd == 'cancel')
    elif args.cmd in ('retry', 'skip'):
        resolve(folder, args.number, args.cmd == 'skip')
    return report(folder)


if __name__ == '__main__':
    try:
        result = main()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if isinstance(result, dict) and result.get('stopped') is False:
            sys.exit(1)
    except Exception as exc:
        print(json.dumps({'error': str(exc)[:300]}, ensure_ascii=False))
        sys.exit(1)

