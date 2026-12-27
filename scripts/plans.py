"""Private local plan ledger. Each worker holds a process lock, not a time-based lease."""
import hashlib
import json
import os
import re
import stat
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

HOME = Path.home() / '.giometry-agent' / 'plans'
FORMATS = {'.md', '.txt', '.docx', '.epub', '.pdf'}


class Busy(Exception):
    pass


class Stopped(Exception):
    pass


class Limit(Exception):
    pass


class InputChanged(Exception):
    pass


def clock():
    return datetime.now()


def stamp():
    return clock().astimezone().isoformat(timespec='seconds')


def plan_dir(value):
    path = Path(value)
    if not path.is_absolute():
        path = HOME / path
    if (not re.fullmatch('[0-9a-f]{32}', path.name) or path.parent != HOME
            or path.resolve() != HOME.resolve() / path.name or not (path / 'plan.json').is_file()):
        raise ValueError('计划不存在，请用 list 查看本机计划')
    return path


@contextmanager
def lock(path, wait=0):
    # Kernel locks disappear on process exit, including crashes.
    with path.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            def acquire():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            def acquire():
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        deadline = time.monotonic() + wait
        while True:
            try:
                acquire()
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise Busy('计划正在运行或更新') from exc
                time.sleep(.05)
        yield


def save(folder, data):
    tmp = folder / 'plan.tmp'
    with tmp.open('w', encoding='utf8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(folder / 'plan.json')


def read(folder):
    data = json.loads((folder / 'plan.json').read_text(encoding='utf8'))
    if 'timing' in data:
        import timing
        timing.validate(folder, data)
    if data['id'] != folder.name or data['schema'] != 1:
        raise ValueError('计划标识或版本不匹配')
    return data


@contextmanager
def edit(folder):
    with lock(folder / 'state.lock', 30):
        data = read(folder)
        yield data
        save(folder, data)


def event(data, name, **details):
    data['history'].append(dict(time=stamp(), action=name, **details))


def regular(file):
    info = file.lstat()
    return stat.S_ISREG(info.st_mode) and not (
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def natural(path):
    return [int(x) if i % 2 else x.casefold()
            for i, x in enumerate(re.split(r'([0-9]+)', path.name))]


def digest(path):
    with path.open('rb') as stream:
        sha = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            sha.update(chunk)
        return sha.hexdigest()


def check_time(at, day):
    if any(value is not None and (not isinstance(value, str) or not value) for value in (at, day)):
        raise ValueError('时间和日期须为非空字符串')
    if at:
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', at):
            raise ValueError('时间请使用 HH:MM')
        if day:
            datetime.strptime(day, '%Y-%m-%d')
    elif day:
        raise ValueError('指定日期还需要时间')


def create(source, at=None, day=None, calls=20):
    check_time(at, day)
    if calls < 1:
        raise ValueError('每天模型调用上限至少为 1')
    source = Path(source).expanduser().absolute()
    if source.is_symlink() or (hasattr(source, 'is_junction') and source.is_junction()):
        raise ValueError('请直接选择原始目录或文件')
    single = source.is_file()
    root = (source.parent if single else source).resolve(strict=True)
    if root.is_relative_to(HOME.resolve()):
        raise ValueError('不能从计划存储目录取书')
    ignored, jobs, seen = [], [], {}
    files = [root / source.name] if single else sorted(root.iterdir(), key=natural)
    for file in files:
        try:
            if (file.name.startswith(('.', '~$')) or file.suffix.lower() not in FORMATS
                    or not regular(file) or not file.stat().st_size):
                ignored.append(dict(name=file.name, reason='非支持文件、链接或空文件'))
                continue
            sha = digest(file)
        except OSError:
            ignored.append(dict(name=file.name, reason='无法读取'))
            continue
        if sha in seen:
            ignored.append(dict(name=file.name, reason='内容重复', duplicate_of=seen[sha]))
            continue
        seen[sha] = file.name
        jobs.append(dict(number=len(jobs)+1, name=file.name, sha=sha, state='queued', attempts=0))
    if not jobs:
        raise ValueError('没有可处理的非空原书文件')
    if len(jobs) > 1 and (not at or day):
        raise ValueError('一次任务请指定单个文件，整批每日执行请设置 --at')
    folder = HOME / uuid.uuid4().hex
    folder.mkdir(mode=0o700, parents=True)
    data = dict(id=folder.name, schema=1, root=str(root), at=at, day=day, jobs=jobs,
                ignored=ignored, state='draft', epoch=0, history=[], last_day=None,
                calls=calls, used={}, cli=None, registered=False)
    event(data, 'preview')
    save(folder, data)
    return folder


def configure(config):
    import shutil
    import sources
    import timing
    if not isinstance(config, dict) or config.keys() - {'sources', 'timing', 'site', 'calls', 'at', 'day', 'dynamic', 'strict'}:
        raise ValueError('通用计划配置字段无效')
    calls = config.get('calls', 20)
    if type(calls) is not int or calls < 1 or type(config.get('strict', False)) is not bool:
        raise ValueError('请核对调用上限和顺序设置')
    folder = HOME / uuid.uuid4().hex
    folder.mkdir(mode=0o700, parents=True)
    data = dict(id=folder.name, schema=1, at=config.get('at'), day=config.get('day'),
                jobs=[], ignored=[], state='draft', epoch=0, history=[], last_day=None,
                strict=config.get('strict', False), calls=calls, used={}, cli=None, registered=False)
    try:
        sources.initialize(data, config.get('sources'), folder)
        timing.initialize(data, config.get('timing', {}), folder)
        if bool(data.get('continuous')) != (data['timing']['mode'] == 'watch'):
            raise ValueError('监听目录与 watch 调度需配套使用')
        if 'site' in config:
            import private_site
            private_site.initialize(data, config['site'], folder)
        if 'dynamic' in config:
            spec = config['dynamic']
            if (not data.get('continuous') or 'site' in data or not isinstance(spec, dict)
                    or set(spec) != {'scope', 'limit'} or type(spec['limit']) is not int
                    or not 1 <= spec['limit'] <= 1000 or not isinstance(spec['scope'], str)
                    or not re.fullmatch(r'[^/\\]{1,120}', spec['scope']) or not spec['scope'].strip() or not spec['scope'].isprintable()):
                raise ValueError('监听授权需填写来源说明（勿含路径）和 1 至 1000 本上限')
            data['dynamic'] = dict(spec, scope=spec['scope'].strip())
        event(data, 'preview')
        save(folder, data)
    except Exception:
        shutil.rmtree(folder)
        raise
    return folder


def snapshot(data, job, work):
    root = Path(data['root'])
    source = root / job['name']
    copy = work / ('input' + source.suffix.lower())
    if copy.exists():
        if not regular(copy) or digest(copy) != job['sha']:
            raise InputChanged('工作副本已变化，停止处理')
        return copy
    tmp = work / 'copy.tmp'
    try:
        if not regular(source) or source.resolve() != root / source.name:
            raise InputChanged('原书路径已变化或指向链接')
        with source.open('rb') as src, tmp.open('wb') as dst:
            for block in iter(lambda: src.read(1024*1024), b''):
                dst.write(block)
        if digest(tmp) != job['sha']:
            raise InputChanged('原书版本已变化，请恢复原文件或另建计划')
        tmp.replace(copy)
        return copy
    except OSError as exc:
        raise InputChanged('无法取得原书副本，请检查文件和可用空间') from exc
    finally:
        tmp.unlink(missing_ok=True)


def choose(data, now):
    if data['state'] != 'active':
        return None
    today = now.date().isoformat()
    if data['at']:
        if now.strftime('%H:%M') < data['at'] or (data['day'] and today != data['day']):
            return None
    job = next((x for x in data['jobs'] if x['state'] in ('running', 'continuing')), None)
    if data['last_day'] and (today < data['last_day'] or today == data['last_day'] and not job):
        return None
    if not job:
        job = next((x for x in data['jobs'] if x['state'] == 'queued'), None)
    if not job:
        return None
    if data['used'].get(today, 0) >= data['calls'] and job.get('budget_day') == today:
        return None
    data['last_day'] = today
    job.update(state='running', attempts=job['attempts']+1, started=stamp())
    job.pop('error', None)
    job.pop('budget_day', None)
    event(data, 'claimed', number=job['number'])
    return job


class Guard:
    def __init__(self, folder, epoch, number):
        self.folder, self.epoch, self.number = folder, epoch, number

    def check(self, data):
        job = data['jobs'][self.number-1]
        if (data['epoch'] != self.epoch or data['state'] != 'active'
                or job['state'] != 'running'):
            raise Stopped()
        return job

    def __call__(self):
        with lock(self.folder / 'state.lock', 30):
            self.check(read(self.folder))

    def charge(self):
        with edit(self.folder) as data:
            self.check(data)
            if 'timing' in data:
                import timing
                return timing.charge(self.folder, data, clock())
            today = clock().date().isoformat()
            if today < data['last_day'] or data['used'].get(today, 0) >= data['calls']:
                raise Limit('已达到调用上限或本机日期回拨')
            data['last_day'] = today
            data['used'][today] = data['used'].get(today, 0)+1

    def submit(self, proc, request):
        # Serialize first handoff with pause/cancel. Never hold the lock for model generation.
        with lock(self.folder / 'state.lock', 30):
            self.check(read(self.folder))
            return proc.communicate(request, timeout=2)


def needs_delivery(job):
    return job['state'] == 'done' and job.get('remote', {}).get('state') not in ('verified', 'removed', 'changed')


def settle(data):
    if data.get('continuous') or any(
            j.get('remote', {}).get('state') == 'scheduled' or
            j.get('sharing', {}).get('state') == 'scheduled' for j in data['jobs']):
        return
    if any(j['state'] in ('queued', 'continuing', 'running') for j in data['jobs']):
        return
    unfinished = any(j.get('sharing', {}).get('state') in ('pending', 'failed', 'review')
        or j['state'] == 'blocked' or (
        ('room' in data or 'site' in data) and needs_delivery(j))
        for j in data['jobs'])
    data['state'] = 'attention' if unfinished else 'complete'
    event(data, data['state'])


def deliver(folder, job, work, receipt):
    if not isinstance(receipt.get('revision'), str) or not receipt['revision'].strip():
        raise ValueError('缺少学习包修订号')
    entry = (work / receipt['entry']).resolve(strict=True)
    if not entry.is_relative_to(work.resolve()) or entry.suffix != '.html':
        raise ValueError('验收入口无效')
    dest = folder / 'delivery' / f"{job['number']:03d}-{Path(job['name']).stem[:60]}.html"
    dest.parent.mkdir(exist_ok=True)
    checksum = digest(entry)
    # Create a new name atomically without clobbering a reader's existing file.
    tmp = folder / 'delivery.tmp'
    try:
        with entry.open('rb') as src, tmp.open('wb') as dst:
            for chunk in iter(lambda: src.read(1024*1024), b''):
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        try:
            os.link(tmp, dest)
        except FileExistsError:
            if not regular(dest) or digest(dest) != checksum:
                raise ValueError('交付位置已有不同内容，未覆盖')
    finally:
        tmp.unlink(missing_ok=True)
    job.update(state='done', entry=str(dest), revision=receipt['revision'], checksum=checksum,
               usage=receipt.get('usage'), finished=stamp())

