"""Opt-in private Giometry delivery. Execution tokens never reach the model or public APIs."""
import hashlib
import json
import re
from pathlib import Path
import secrets
import sys

import plans as p
import timing

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'deep-book-tutor/scripts'))
import publish
from hosting_common import base_url, package_data, page_payload, private_write, require
import tutor


def _request(profile, route, value=None, *, page=False):
    # Never persist server diagnostics, which may echo credentials or book content.
    code = None
    try:
        headers = {'Content-Type': 'application/json'}
        if 'token' in profile:
            headers['Authorization'] = 'Bearer ' + profile['token']
        body = None if value is None else json.dumps(value, ensure_ascii=False).encode()
        code, raw, meta = publish.http(profile['base_url'] + 'v1/' + route, body, headers)
        if code != 200:
            raise ValueError()
        result = raw if page else json.loads(raw)
        if not page and not isinstance(result, dict):
            raise ValueError()
        return result
    except Exception:
        if code == 429 and hasattr(publish, 'budget_message'):
            raise RuntimeError(publish.budget_message(meta)) from None
        raise RuntimeError('书屋请求失败，请核对地址、配对授权、容量和网络后重试') from None


def _profile(folder, data):
    public = data.get('room')
    require(public, '请先配对私人书架')
    profile = tutor.read(folder / 'room-key.json')
    require(profile.get('binding') == public and profile.get('plan') == folder.name,
            '计划与配对凭据不匹配，请重新配对')
    return dict(token=profile['token'], base_url=base_url(public['base_url'], public['dev_local']))


def pair(folder, url, code, device, original=False, dev_local=False, replace=False):
    url = base_url(url, dev_local)
    require(re.fullmatch('[a-f0-9]{24}', code.strip()), '配对码格式无效')
    with p.lock(folder / 'run.lock'), p.edit(folder) as data:
        require(data['state'] in ('draft', 'paused', 'attention', 'complete'), '配对前请先暂停计划')
        require('site' not in data, '私站计划不能同时绑定书屋')
        require(not data.get('continuous') or 'dynamic' in data, '监听投递须明确动态授权范围和上限')
        if data.get('continuous'):
            cfg = data['sources']
            require(cfg.get('private') is True and cfg.get('basis', '').strip() and
                    (not original or cfg.get('original') is True and cfg.get('annotated') is False),
                    '监听目录未获私人上传或附原文授权')
        require(all(j.get('sha') for j in data['jobs']), '请先补齐待补书目再绑定远端版本')
        require(all(j.get('private_allowed', True) and (not original or j.get('original_allowed', True))
                    for j in data['jobs']), '书源未获私人上传或附原文授权')
        dest = folder / 'room-key.json'
        require(replace or not (data.get('room') or dest.exists()), '已绑定书屋，替换需指定 --replace')
        if data.get('room'):
            require(data['room']['base_url'] == url and data['room']['original'] is original,
                    '重配不能更换站点或原文范围')
        require(len(data['jobs']) <= 1000, '书单超过 1000 本，请分批配对')
        profile = dict(base_url=url)
        caps = _request(profile, 'capabilities')
        require(caps.get('agent_private') == 1, '此站点不支持 Agent 私人投递')
        request = dict(code=code.strip(), plan=folder.name, device=device,
                       original=original, sources=[j['sha'] for j in data['jobs']])
        if 'dynamic' in data:
            require(caps.get('agent_dynamic') == 1, '站点未支持监听授权')
            request['dynamic'] = data['dynamic']
        if data.get('room'):
            request['owner_tag'] = data['room']['owner_tag']
        result = _request(profile, 'agent/pair', request)
        require(result.get('state') == 'pending' and result.get('plan') == folder.name
                and re.fullmatch('[a-zA-Z0-9_-]{43}', result.get('token', ''))
                and re.fullmatch('[a-f0-9]{32}', result.get('agent_id', ''))
                and re.fullmatch('[a-f0-9]{64}', result.get('owner_tag', ''))
                and result['owner_tag'] == request.get('owner_tag', result['owner_tag']), '配对响应无效')
        binding = dict(base_url=url, dev_local=dev_local, original=original,
                       sharing=caps.get('agent_sharing') == 1,
                       agent_id=result['agent_id'], owner_tag=result['owner_tag'], device=device)
        tmp = folder / ('room-' + secrets.token_hex(12) + '.tmp')
        private_write(tmp, dict(token=result['token'], plan=folder.name, binding=binding))
        tmp.replace(dest)
        previous = data.get('room')
        data['room'] = binding
        data.pop('synced_count', None)
        data.pop('room_error', None)
        for job in data['jobs']:
            if job['state'] == 'done':
                job['historical'] = True
                if previous and 'sharing' in job:
                    job.setdefault('sharing_history', []).append(dict(
                        job.pop('sharing'), agent_id=previous['agent_id'], archived=p.stamp()))
                job['remote'] = dict(state='pending', sha256=job.get('remote', {}).get('sha256'))
                if data['state'] == 'complete':
                    data['state'] = 'attention'
        p.event(data, 'paired', agent_id=binding['agent_id'])


def sync_sources(folder):
    # Serialize the remote manifest update with local cancellation. Replays are idempotent.
    with p.edit(folder) as data:
        if data['state'] != 'active':
            return
        if data.get('synced_count') == len(data['jobs']) and not any(
                j.get('superseded') and not j.get('retired') for j in data['jobs']):
            return
        profile = _profile(folder, data)
        remote = status(folder, data, active=True, syncing=True)
        version = remote['version']
        for job in data['jobs']:
            if job['number'] > remote['count'] or not job.get('superseded') or job.get('retired'):
                continue
            result = _request(profile, f"agent/jobs/{job['number']}/supersede", dict(version=version))
            require(result.get('state') == 'superseded' and result.get('number') == job['number'],
                    '旧版审核失效未确认')
            job['retired'] = True
            if job.get('sharing', {}).get('state') in ('review', 'scheduled', 'pending'):
                job['sharing']['state'] = 'stale'
            p.event(data, 'superseded', number=job['number'])
        if remote['count'] < len(data['jobs']):
            require(all(j.get('private_allowed') and (not data['room']['original'] or j.get('original_allowed'))
                        for j in data['jobs'][remote['count']:]), '新增来源未获私人上传或附原文授权')
            result = _request(profile, 'agent/append',
                              dict(version=version, sources=[j['sha'] for j in data['jobs']]))
            require(result.get('count') == len(data['jobs']) and result.get('version') == version,
                    '新增书目未获确认')
        data['synced_count'] = len(data['jobs'])


def status(folder, data, *, active=False, capacity=False, syncing=False):
    result = _request(_profile(folder, data), 'agent/status')
    binding = data['room']
    require(result.get('plan') == folder.name and result.get('agent_id') == binding['agent_id']
            and result.get('original') is binding['original'] and result.get('dynamic') == data.get('dynamic')
            and (0 <= result['count'] <= len(data['jobs']) if syncing else result.get('count') == len(data['jobs'])),
            '远端授权与本地计划不一致')
    if active:
        require(result['state'] == 'active', '私人投递尚未获准或已停用，请在书屋核对授权')
    if capacity:
        require(result['capacity']['available'] is True, '私人书架或站点空间不足，已停止领取新书')
    return {key: result[key] for key in ('agent_id', 'plan', 'state', 'original', 'count',
            'uploaded', 'expires', 'version', 'capacity', 'policy') if key in result}


pending = p.needs_delivery


def _check(folder, epoch):
    data = p.read(folder)
    if data['state'] not in ('attention', 'active') or data['epoch'] != epoch:
        raise p.Stopped('计划已停用或授权发生变化')


def _send(folder, data, job):
    require(job.get('private_allowed', True) and (not data['room']['original'] or job.get('original_allowed', True)),
            '书源未获私人上传或附原文授权')
    require(timing.due(data, job, p.clock(), 'private'), '未到私人上架时间')
    number = job['number']
    key = f"ga-{folder.name}-{number}"
    profile = _profile(folder, data)
    remote = status(folder, data, active=True)
    route = f'agent/jobs/{number}'
    receipt = _request(profile, route)
    prior = job.get('remote', {}).get('sha256')
    if prior:
        require(receipt['state'] != 'waiting' and receipt.get('sha256') == prior, '既有回执不匹配，未重新投递')
    if receipt['state'] in ('removed', 'changed'):
        require(receipt['book_id'] == key and receipt['source_sha256'] == job['sha']
                and receipt['revision'] == job['revision'], '历史投递回执不匹配')
        return dict(state=receipt['state'], sha256=prior, checked=p.stamp())
    if not prior:
        path = folder / 'jobs' / str(number) / 'package'
        raw = (path / 'index.html').read_bytes()
        require(hashlib.sha256(raw).hexdigest() == job['checksum'], '本地学习包与验收回执不符')
        package = package_data(path, data['room']['original'])
        verified = page_payload(raw)
        require(verified['book'] == package['book'] and
                (not data['room']['original'] or verified['source_reader'] == package['source_reader']),
                '学习包与本地验收版本不一致')
        meta = package['book']['book']
        require(meta['id'] == key and meta['source_sha256'] == job['sha']
                and tutor.revision(package['book']) == job['revision'], '来源或修订号与计划不符')
    if receipt['state'] == 'waiting':
        require(remote['capacity']['available'] is True, '私人书架或站点空间不足，请释放空间后补投')
        version = remote['version']
        claim = _request(profile, route + '/claim', dict(version=version))
        require(claim['version'] == version, '授权版本已变化')
        # Serialize the actual handoff with local pause and cancellation.
        with p.lock(folder / 'state.lock', 30):
            _check(folder, data['epoch'])
            try:
                receipt = _request(profile, route + '/books',
                                   dict(lease=claim['lease'], version=version, package=package))
            except RuntimeError:
                receipt = None
        if receipt is None:
            receipt = _request(profile, route)
    require(receipt['state'] == 'uploaded', '书屋未确认上传，或原版本已更新或移除，未覆盖')
    url = f"{profile['base_url']}books/{key}/"
    require(receipt['url'] == url and receipt['source_sha256'] == job['sha']
            and receipt['revision'] == job['revision'] and receipt['book_id'] == key,
            '私人上传回执不匹配')
    try:
        code, _, meta = publish.http(url)
        if hasattr(publish, 'check_budget'):
            publish.check_budget(code, meta)
        require(code in (303, 401, 403), '未确认私人阅读保护')
        if hasattr(publish, 'readback'):
            raw = publish.readback(profile['base_url'] + 'v1/' + route + '/page', receipt,
                                   {'Authorization': 'Bearer ' + profile['token']})
        else:  # Protocol 1 with a pre-resume Tutor installation.
            raw = _request(profile, route + '/page', page=True)
            require(len(raw) == receipt['bytes'] and hashlib.sha256(raw).hexdigest() == receipt['sha256'],
                    '书屋回读校验失败，请检查文件摘要')
        # A previously verified page is byte-identical, even if local work files were cleaned.
        if not prior:
            payload = page_payload(raw)
            require(payload['book'] == package['book'] and payload['revision'] == job['revision']
                    and payload['source_reader'] == package['source_reader']
                    and payload['session'] == tutor.empty_session(package['book'])
                    and payload['cloud_sync'] is True and payload['shared'] is False,
                    '书屋回读校验失败，请检查版本、原文和学习记录')
    except Exception as exc:
        reason = str(exc) if type(exc) is ValueError else '书屋连接失败'
        raise RuntimeError(f'已上传，验证未完成。{reason}。恢复后仅需补投核验，勿重复上传') from None
    result = dict(state='verified', url=url, sha256=receipt['sha256'], checked=p.stamp())
    policy = remote.get('policy')
    if data['room'].get('sharing', True) and job.get('share_allowed', True) and isinstance(policy, dict) and policy.get('mode') not in (None, 'never') and not job.get('historical'):
        result['policy'] = policy
    return result


def push(folder, number=None):
    """Caller holds run.lock. No model calls, no rewriting a remotely changed book."""
    with p.lock(folder / 'state.lock', 30):
        data = p.read(folder)
        require(data.get('room') and data['state'] in ('active', 'attention'), '请先配对并确认计划未暂停或取消')
    jobs = [job for job in data['jobs'] if pending(job) and (number is None or job['number'] == number)]
    require(jobs, '没有符合条件的待投递成果')
    for job in jobs:
        n = job['number']
        try:
            result = _send(folder, data, job)
        except p.Stopped:
            raise
        except Exception as exc:
            reason = str(exc) if type(exc) in (ValueError, RuntimeError) else '请求或回读失败，请检查书屋和本地成果'
            result = dict(state='failed', error=reason[:200], sha256=job.get('remote', {}).get('sha256'))
        policy = result.pop('policy', None)
        with p.edit(folder) as current:
            _check(folder, data['epoch'])
            item = current['jobs'][n-1]
            item['remote'] = result
            if policy:
                due = timing.due(current, item, p.clock(), 'public')
                item['sharing'] = dict(state='pending' if due else 'scheduled',
                                       version=policy.get('version'), mode=policy['mode'])
            elif result['state'] == 'verified' and current.get('timing', {}).get('target') == 'public':
                p.event(current, 'public_unavailable', number=n)
            current.pop('room_error', None)
            p.event(current, 'private_' + result['state'], number=n)
            p.settle(current)
        if result['state'] == 'failed':
            raise RuntimeError(result['error'])
        if policy and due:
            import sharing
            sharing.process(folder, n, retry=True, automatic=True)
