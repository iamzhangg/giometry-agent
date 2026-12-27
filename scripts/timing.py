"""Plan-local calendar, execution ownership and per-user device limits."""
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import plans as p


def _zone(name):
    if name == 'UTC':
        return timezone.utc
    if re.fullmatch(r'[+-](?:[01]\d|2[0-3]):[0-5]\d', name):
        offset = timedelta(hours=int(name[1:3]), minutes=int(name[4:]))
        return timezone(offset if name[0] == '+' else -offset)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError('时区不可用，请提供 UTC、固定偏移或安装对应 IANA 时区数据') from exc


def _device(folder):
    if os.name == 'nt':
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography',
                            access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            machine = winreg.QueryValueEx(key, 'MachineGuid')[0]
    else:
        machine = Path('/etc/machine-id').read_text().strip()
    if not machine:
        raise ValueError('无法核实执行设备')
    identity = [machine, str(Path.home().resolve()), str(folder.resolve())]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def validate(folder, data):
    if 'timing' in data and data['timing']['device'] != _device(folder):
        raise ValueError('计划执行设备或存储位置变化，请先停用旧设备并核对任务账本')


def initialize(data, config, folder):
    offset = p.clock().astimezone().strftime('%z')
    default_mode = 'once' if data['day'] or not data['at'] else 'daily'
    options = dict(mode=default_mode, timezone=offset[:3]+':'+offset[3:], weekdays=list(range(1, 8)),
                   per_week=7, per_day=1, target='start', lead_minutes=0, until=None,
                   missed='catch_up', concurrency=1, shared_calls=None)
    if not isinstance(config, dict) or config.keys() - options.keys():
        raise ValueError('调度配置含未知字段')
    options.update(config)
    mode = options['mode']
    if mode not in ('once', 'daily', 'weekly', 'continuous', 'watch'):
        raise ValueError('未知调度模式')
    if not isinstance(options['timezone'], str):
        raise ValueError('时区格式错误')
    _zone(options['timezone'])
    p.check_time(data['at'], data['day'])
    if mode == 'once':
        if bool(data['at']) != bool(data['day']) or len(data['jobs']) > 1:
            raise ValueError('一次执行仅支持单本，定时请同时指定日期和时间')
    elif data['day'] or (mode in ('daily', 'weekly') and not data['at']):
        raise ValueError('重复计划不指定单次日期，日计划和周计划需要时间')
    if options['until'] is not None:
        end = options['until']
        if (not isinstance(end, str) or date.fromisoformat(end).isoformat() != end
                or data['day'] and data['day'] > end):
            raise ValueError('结束日期无效')
    if options['missed'] not in ('catch_up', 'skip') or (options['missed'] == 'skip' and not data['at']):
        raise ValueError('错过策略无效')
    for key in ('concurrency', 'shared_calls', 'per_day', 'per_week', 'lead_minutes'):
        value = options[key]
        if key == 'shared_calls' and value is None:
            continue
        if type(value) is not int or value < (0 if key == 'lead_minutes' else 1):
            raise ValueError(f'{key} 数值无效')
    days = options['weekdays']
    if (not isinstance(days, list) or not days or any(type(x) is not int or not 1 <= x <= 7 for x in days)
            or len(set(days)) != len(days) or mode != 'weekly' and {'weekdays', 'per_week'} & config.keys()):
        raise ValueError('周计划请用不重复的 1 至 7 指定星期')
    if mode in ('once', 'daily', 'weekly') and options['per_day'] != 1:
        raise ValueError('仅连续或监听模式允许一天多本')
    if mode == 'weekly' and 'per_week' in config and options['per_week'] > len(days):
        raise ValueError('周上限超过可用天数')
    target = options['target']
    if (target not in ('start', 'private', 'public') or target == 'start' and options['lead_minutes']
            or target != 'start' and (not data['at'] or not 0 < options['lead_minutes'] < 1440
                                     or mode in ('continuous', 'watch'))):
        raise ValueError('定点上架请指定时间和 1 至 1439 分钟的实测提前量')
    validate(folder, data)
    data['timing'] = dict(options, device=_device(folder))


def today(data, now):
    if 'timing' in data:
        now = now.astimezone(_zone(data['timing']['timezone']))
    return now.date().isoformat()


def _window(data, now):
    """Return the eligible local date and absolute deadline, without consuming a slot."""
    if data['state'] != 'active':
        return None
    cfg = data['timing']
    zone = _zone(cfg['timezone'])
    local = now.astimezone(zone)
    day = local.date()
    key = day.isoformat()
    if data['last_day'] and data['last_day'] > key:
        return None
    if cfg['until'] and key > cfg['until']:
        data['state'] = 'attention'
        p.event(data, 'schedule_ended')
        return None
    running = next((j for j in data['jobs'] if j['state'] in ('running', 'continuing')), None)
    if running:
        if running.get('budget_day') == key:
            return None
        return running.get('slot_day', key), running.get('deadline')
    if data['at']:
        wall = time.fromisoformat(data['at'])
        # Compute elapsed time on the UTC timeline, including DST transitions.
        instant = local.astimezone(timezone.utc)
        day = date.fromisoformat(data['day']) if data['day'] else day
        deadline = datetime.combine(day, wall, zone).astimezone(timezone.utc)
        lead = timedelta(minutes=cfg['lead_minutes'])
        if not data['day'] and lead:
            tomorrow = datetime.combine(day+timedelta(days=1), wall, zone).astimezone(timezone.utc)
            if instant >= tomorrow-lead:
                day += timedelta(days=1)
                deadline = tomorrow
        if instant < deadline-lead:
            return None
        if cfg['missed'] == 'skip' and instant >= deadline-lead+timedelta(minutes=1):
            if data['day']:
                data['state'] = 'attention'
                p.event(data, 'missed_once', deadline=deadline.isoformat())
            return None
    else:
        deadline = None
    slot_day = day.isoformat()
    if cfg['until'] and slot_day > cfg['until']:
        return None
    if cfg['mode'] == 'weekly':
        monday = (day-timedelta(days=day.weekday())).isoformat()
        if day.isoweekday() not in cfg['weekdays'] or sum(
                monday <= j.get('slot_day', '') <= slot_day for j in data['jobs']) >= cfg['per_week']:
            return None
    if cfg['per_day'] == 1 and data['last_day'] == key:
        return None
    if sum(j.get('slot_day') == slot_day for j in data['jobs']) >= cfg['per_day']:
        return None
    return slot_day, deadline.isoformat() if deadline else None


def ready(data, now):
    return _window(data, now) is not None if 'timing' in data else data['state'] == 'active'


def choose(data, now):
    if 'timing' not in data:
        return p.choose(data, now)
    window = _window(data, now)
    if not window:
        return None
    job = next((j for j in data['jobs'] if j['state'] in ('running', 'continuing')), None)
    if not job:
        job = next((j for j in data['jobs'] if j['state'] == 'queued'), None)
    if not job:
        return None
    day, deadline = window
    data['last_day'] = today(data, now)
    job.update(state='running', attempts=job['attempts']+1, started=now.astimezone().isoformat(),
               slot_day=day, deadline=deadline)
    job.pop('error', None)
    job.pop('budget_day', None)
    p.event(data, 'claimed', number=job['number'], slot_day=day, deadline=deadline)
    if deadline and data['timing']['target'] == 'start' and job['attempts'] == 1:
        due(data, job, now, 'start')
    return job


def due(data, job, now, stage):
    """Gate the requested stage only. A late tick never changes the original deadline."""
    if data.get('timing', {}).get('target') != stage or not job.get('deadline'):
        return True
    elapsed = (now.astimezone(timezone.utc)-datetime.fromisoformat(job['deadline'])).total_seconds()
    if elapsed < 0:
        return False
    if elapsed >= 60 and 'late_seconds' not in job:
        job['late_seconds'] = int(elapsed)
        p.event(data, 'late', number=job['number'], stage=stage, seconds=int(elapsed))
    return True


@contextmanager
def slot(folder, data):
    """Each live worker owns a kernel lock. Ignore stale metadata after process exit."""
    validate(folder, data)
    root = folder.parent
    limit = data.get('timing', {}).get('concurrency', 1)
    with ExitStack() as worker:
        with p.lock(root / 'slots.lock', 30):
            active = 0
            for path in root.glob('worker-*.lock'):
                try:
                    with p.lock(path):
                        pass
                except p.Busy:
                    active += 1
                    limit = min(limit, int(path.stem.split('-')[1]))
                else:
                    path.unlink()
            if active >= limit:
                raise p.Busy('设备并发已满')
            worker.enter_context(p.lock(root / f"worker-{limit}-{folder.name}.lock"))
        yield


def charge(folder, data, now):
    """Reserve before submission. A crash may overcount a call but cannot restore it."""
    validate(folder, data)
    key = today(data, now)
    if (data['last_day'] and key < data['last_day']) or data['used'].get(key, 0) >= data['calls']:
        raise p.Limit('已达到调用上限或本机日期回拨')
    utc_day = now.astimezone(timezone.utc).date().isoformat()
    root = folder.parent
    path = root / 'usage.json'
    with p.lock(root / 'usage.lock', 30):
        if path.exists():
            usage = json.loads(path.read_text(encoding='utf8'))
            if (not isinstance(usage, dict) or type(usage.get('calls')) is not int or usage['calls'] < 0
                    or date.fromisoformat(usage['day']).isoformat() != usage['day']
                    or usage['limit'] is not None and (type(usage['limit']) is not int or usage['limit'] < 1)):
                raise ValueError('共享调用账本无效，请核对后恢复')
        else:
            usage = None
        if usage is None or usage['day'] < utc_day:
            usage = dict(day=utc_day, calls=0, limit=None)
        if usage['day'] > utc_day:
            raise p.Limit('本机日期回拨')
        limit = data.get('timing', {}).get('shared_calls')
        if limit is not None:
            usage['limit'] = min(limit, usage['limit'] or limit)
        exhausted = usage['limit'] is not None and usage['calls'] >= usage['limit']
        if not exhausted:
            usage['calls'] += 1
        tmp = path.with_suffix('.tmp')
        with tmp.open('w', encoding='utf8') as stream:
            json.dump(usage, stream)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(path)
        if exhausted:
            raise p.Limit('已达到本机账户共享调用上限')
    data['last_day'] = key
    data['used'][key] = data['used'].get(key, 0)+1
