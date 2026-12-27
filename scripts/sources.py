"""Resolve an explicitly authorized reading list into plan-local immutable inputs."""
import os
import re
import shutil
import tempfile
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener

import plans as p


def _edition(title, number, sha, difficulty='intro'):
    return dict(title=title, author='Plato', language='en', translator='Benjamin Jowett',
                edition=f'Project Gutenberg #{number}', topics=['哲学', 'philosophy'],
                difficulty=difficulty, quality=5, complete=True, annotated=False, sha256=sha,
                url=f'https://raw.githubusercontent.com/GITenberg/{title}_{number}/master/{number}.txt')


PUBLIC = [
    _edition('Crito', 1657, 'd280d8c9236aeadafe0828d3108da410470a342380765c0eb594da7e7ea8b727'),
    _edition('Apology', 1656, '751ccda3a1ad39035b3ecf8e35d6132da8d1049c6e1875b188ce7ce6bf13786e'),
    _edition('Phaedo', 1658, '255b4eb8564d0d44fb62db73d75522520969872d6d7083217dd9287af7019b51', 'advanced'),
]
FIELDS = ('title', 'author', 'language', 'translator', 'edition')
RIGHTS = ('model', 'private', 'share', 'original')
URL = re.compile(r'https://raw\.githubusercontent\.com/[\w.-]+/[\w.-]+/[\w./-]+\.txt', re.ASCII)
TEMP = re.compile(r'(^[.~]|[._ -](tmp|part|download|crdownload|partial|temp)$)', re.I)
SAMPLE = re.compile(r'试读|节选|目录页|书评|(?:^|\W)(sample|preview|excerpt)(?:$|\W)', re.I)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _download(url):
    try:
        with build_opener(_NoRedirect).open(url, timeout=12) as response:
            if response.status != 200 or response.headers.get_content_type() != 'text/plain':
                raise ValueError('未取得完整纯文本')
            raw = response.read(8 * 1024 * 1024 + 1)
    except HTTPError as exc:
        exc.close()
        raise ValueError(f'来源受限或断链 HTTP {exc.code}') from exc
    except (OSError, HTTPException) as exc:
        raise ValueError('联网失败或来源不可达') from exc
    if len(raw) > 8 * 1024 * 1024 or not raw.strip():
        raise ValueError('原书为空或超过 8 MiB')
    return raw


def _root(value):
    path = Path(value).expanduser().absolute()
    if (path.drive.startswith('\\\\') or not path.is_dir() or path.resolve() != path
            or path.is_relative_to(p.HOME.resolve())):
        raise ValueError('请选择计划存储区以外的真实原书目录')
    return path


def _valid(path):
    return (path.suffix.lower() in p.FORMATS and not TEMP.search(path.stem)
            and p.regular(path) and path.resolve() == path and path.stat().st_size > 0)


def _files(root):
    for path in sorted(root.iterdir(), key=p.natural):
        try:
            if _valid(path):
                yield path
        except OSError:
            continue


def _match(row, query):
    return all(row.get(k) == v if k == 'url' else row.get(k, '').casefold() == v.casefold()
               for k, v in query.items())


def _version(row):
    return tuple(row.get(k, '').casefold() for k in FIELDS)


def _existing(folder, sha, row):
    """Only expose a reference to a prior local result, never inherit its rights."""
    if folder.parent != p.HOME:
        return None
    for other in p.HOME.iterdir():
        if other == folder or not re.fullmatch('[0-9a-f]{32}', other.name):
            continue
        try:
            if other.resolve() != other or not p.regular(other / 'plan.json'):
                continue
            for job in p.read(other)['jobs']:
                if job['state'] == 'done' and (job['sha'] == sha or all(_version(row))
                        and _version(job.get('source', {})) == _version(row)):
                    return dict(plan=other.name, number=job['number'])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return None


def _query(item):
    if isinstance(item, str):
        item = {'url' if '://' in item else 'title': item}
    if (not isinstance(item, dict) or not (item.get('title') or item.get('url'))
            or set(item) - {*FIELDS, 'url'} or any(not isinstance(v, str) or not v.strip() for v in item.values())):
        raise ValueError('书单项须为书名、网址或有书名的版本条件')
    if 'url' in item and (not URL.fullmatch(item['url']) or '..' in item['url'].split('/')):
        raise ValueError('仅接受公开镜像的 HTTPS 纯文本网址，不能包含账号、参数或片段')
    return item


def _catalog(config):
    rows = []
    indexed = set()
    urls = set()
    for item in config.get('catalog', []):
        if (not isinstance(item, dict) or not item.get('title')
                or ('path' in item) == ('url' in item)
                or any(not isinstance(item.get(k, ''), str) for k in FIELDS)
                or type(item.get('quality', 0)) is not int
                or not 0 <= item.get('quality', 0) <= 5
                or not isinstance(item.get('topics', []), list)
                or any(not isinstance(t, str) for t in item.get('topics', []))):
            raise ValueError('候选须含书名、唯一来源，质量为 0 到 5 的整数')
        row = item.copy()
        if 'path' in row:
            if not isinstance(row['path'], str) or not row['path'].strip():
                raise ValueError('候选路径须为非空文字')
            path = Path(row['path']).expanduser().absolute()
            if str(path.parent) not in config['roots']:
                raise ValueError('候选超出授权目录')
            if path in indexed:
                raise ValueError('同一路径只能声明一次')
            row['path'] = str(path)
            indexed.add(path)
        else:
            _query({'url': row['url']})
            if (not all(row.get(k, '').strip() for k in FIELDS)
                    or not isinstance(row.get('sha256'), str)
                    or not re.fullmatch('[0-9a-f]{64}', row['sha256'])):
                raise ValueError('网络候选缺少本版元数据或完整原书摘要')
            if row['url'] in urls:
                raise ValueError('同一网址只能声明一次')
            urls.add(row['url'])
        rows.append(row)
    for root in config['roots']:
        rows.extend(dict(path=str(path), title=path.stem, complete=True)
                    for path in _files(Path(root)) if path not in indexed)
    return rows + [item for item in PUBLIC if item['url'] not in urls]


def _resolve(rows, query):
    hits = [row for row in rows if _match(row, query)]
    local = [r for r in hits if 'path' in r]
    if local:
        hits = local
    if not hits:
        raise ValueError('未命中授权书目，请补入完整原书')
    full = [row for row in hits if row.get('complete') is True]
    if not full:
        raise ValueError('仅有试读或未确认是完整原书')
    if len(full) > 1 and (len({_version(r) for r in full}) > 1 or not all(_version(full[0]))):
        choices = [' / '.join(r.get(k, '?') for k in FIELDS) for r in full[:6]]
        raise ValueError('版本有歧义，请指定作者、译者或版次：' + '；'.join(choices))
    return max(full, key=lambda row: row.get('quality', 0))


def _open_source(path):
    if os.name != 'nt':
        return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb')
    # Deny concurrent write/delete while copying, including an already open writer.
    import ctypes
    import msvcrt
    from ctypes import wintypes
    create = ctypes.windll.kernel32.CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError()
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), 'rb')


def _cache(data, folder, row, number, expected=None):
    config = data['sources']
    origin = row.get('path') or row['url']
    if row.get('complete') is not True or SAMPLE.search(row['title']) or SAMPLE.search(Path(origin).stem):
        raise ValueError('仅有试读或未确认是完整原书')
    if row.get('model', True) is not True:
        raise ValueError('本版本未授权交给模型')
    root = folder / 'inputs'
    if root.resolve() != root or root != Path(data['root']):
        raise ValueError('原书缓存路径已变更')
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        if 'path' in row:
            path = Path(origin)
            if not _valid(path):
                raise ValueError('本地原书为空、临时文件或链接')
            with _open_source(path) as src, tmp.open('wb') as dest:
                shutil.copyfileobj(src, dest)
        else:
            if config.get('network') is not True:
                raise ValueError('未授权联网，未外搜')
            if data['searches'] >= config['max_searches']:
                raise ValueError('网络取书次数已用完')
            data['searches'] += 1
            tmp.write_bytes(_download(origin))
        sha = p.digest(tmp)
        if sha != row.get('sha256', sha) or expected and sha != expected:
            raise ValueError('版本摘要不符或写入尚未完成')
        for other in data['jobs']:
            if (other['sha'] == sha or all(_version(row)) and other['sha']
                    and _version(other['source']) == _version(row)):
                raise ValueError(f"重复版本，已列为第 {other['number']} 本")
        name = f'{number:04d}-' + re.sub(r'[^\w -]', '_', row['title'])[:60] + Path(origin).suffix.lower()
        tmp.replace(root / name)
    finally:
        tmp.unlink(missing_ok=True)
    source = {k: row.get(k, '') for k in FIELDS}
    basis = config.get('basis', '').strip()
    source.update(origin=origin, acquired=p.stamp(), basis=basis, annotated=row.get('annotated'))
    rights = {k: bool(basis) and config.get(k) is True and row.get(k, True) is True for k in RIGHTS}
    clean = row.get('annotated') is False and not re.search(r'批注|笔记|annotat', origin, re.I)
    job = dict(number=number, name=name, sha=sha, source=source, state='queued', attempts=0,
               private_allowed=rights['private'], original_allowed=rights['private'] and rights['original'] and clean,
               share_allowed=rights['share'] and clean)
    prior = _existing(folder, sha, row)
    if prior:
        job['reuse_candidate'] = prior
    return job


def _enqueue(data, folder, query, rows, topic=False):
    n = len(data['jobs']) + 1
    label = query.get('title') or query['url']
    try:
        row = _resolve(rows, query)
        job = _cache(data, folder, row, n)
    except (OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else '无法读取原书或写入缓存'
        if topic or reason.startswith('重复版本'):
            data['ignored'].append(dict(name=label, reason=reason))
            return
        job = dict(number=n, name=label, sha='', state='blocked', missing=True, error=reason,
                   attempts=0, request=query, share_allowed=False, original_allowed=False, private_allowed=False)
    if topic:
        job['selection'] = f"匹配主题 {data['sources']['topic']}，难度 {row.get('difficulty', '未标注')}，版本质量 {row.get('quality', 0)}/5"
    data['jobs'].append(job)


def initialize(data, config, folder):
    if not isinstance(config, dict) or sum(k in config for k in ('items', 'topic', 'watch')) != 1:
        raise ValueError('请选择书单、主题或监听目录之一')
    config = config.copy()
    if config.get('model') is not True:
        raise ValueError('须明确授权模型处理原书')
    if not isinstance(config.get('basis', ''), str):
        raise ValueError('授权依据须为文字')
    for key in ('watch', 'language', 'difficulty'):
        if key in config and (not isinstance(config[key], str) or not config[key].strip()):
            raise ValueError(f'{key} 须为非空文字')
    for key in ('roots', 'exclude'):
        if not isinstance(config.get(key, []), list) or any(
                not isinstance(v, str) or not v.strip() for v in config.get(key, [])):
            raise ValueError(f'{key} 须为文字列表')
    if not isinstance(config.get('catalog', []), list):
        raise ValueError('catalog 须为列表')
    config['roots'] = [str(_root(root)) for root in config.get('roots', [])]
    for key, default, maximum in [('max_searches', 5, 100), ('limit', 10, 1000), ('stable_seconds', 30, 86400)]:
        value = config.setdefault(key, default)
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f'{key} 须为 1 至 {maximum} 的整数')
    root = folder / 'inputs'
    root.mkdir(mode=0o700)
    data.update(sources=config, root=str(root), searches=0)
    if 'watch' in config:
        if config.get('catalog') or config['roots']:
            raise ValueError('监听只允许指定一个独立目录')
        config['watch'] = str(_root(config['watch']))
        data.update(continuous=True, observations={})
        return
    rows = _catalog(config)
    if 'items' in config:
        if not isinstance(config['items'], list) or not config['items']:
            raise ValueError('请提供非空书单')
        for query in list(map(_query, config['items'])):
            _enqueue(data, folder, query, rows)
        return
    topic = config['topic']
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError('请指定选书主题')
    local_titles = {r['title'].casefold() for r in rows if 'path' in r}
    for row in sorted(rows, key=lambda r: ('url' in r, -r.get('quality', 0))):
        if len(data['jobs']) >= config['limit']:
            break
        if ('url' in row and row['title'].casefold() in local_titles
                or topic.casefold() not in [s.casefold() for s in row.get('topics', [])]
                or row['title'].casefold() in {x.casefold() for x in config.get('exclude', [])}
                or any(k in config and row.get(k) != config[k] for k in ('language', 'difficulty'))):
            continue
        _enqueue(data, folder, {'title': row['title']}, [row], topic=True)
    if not data['jobs']:
        data['source_notice'] = '本次未找到合格的完整原书'


def refresh(data, folder, now):
    config = data.get('sources', {})
    if 'watch' not in config or data['state'] != 'active':
        return
    previous = data['observations']
    observations = {}
    known = {job['sha'] for job in data['jobs']}
    try:
        paths = list(_files(_root(config['watch'])))
    except (OSError, ValueError):
        data['source_notice'] = '监听目录不可用或已变更'
        return
    data.pop('source_notice', None)
    for path in paths:
        try:
            sha = p.digest(path)
            changed = [j for j in data['jobs'] if j['source']['origin'] == str(path)
                       and j['sha'] != sha and not j.get('superseded')]
            if sha in known and not changed:
                continue
            old = previous.get(path.name, {})
            signature = [sha, path.stat().st_mtime_ns]
            if old.get('signature') != signature:
                observations[path.name] = dict(signature=signature, since=now.timestamp())
                continue
            if now.timestamp() - old['since'] < config['stable_seconds']:
                observations[path.name] = old
                continue
            if changed:
                # Re-open with the same writer exclusion as a real copy, even at cap.
                import hashlib
                with _open_source(path) as stream:
                    digest = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(block)
                    if digest.hexdigest() != sha:
                        continue
            for prior in changed:
                prior.update(superseded=True, share_allowed=False)
                if prior['state'] == 'queued':
                    prior['state'] = 'skipped'
            if sha in known:
                continue
            if 'dynamic' in data and len(data['jobs']) >= data['dynamic']['limit']:
                data['source_notice'] = '已达到监听授权书目上限'
                continue
            row = dict(path=str(path), title=path.stem, complete=True, annotated=config.get('annotated'))
            job = _cache(data, folder, row, len(data['jobs'])+1, expected=sha)
            destination = data.get('room') or data.get('site')
            if destination and (not job['private_allowed'] or destination['original'] and not job['original_allowed']):
                (folder / 'inputs' / job['name']).unlink()
                data['source_notice'] = '监听文件未获目标所需授权，已隔离，请核对批注和原文权限'
                observations[path.name] = old
                continue
            data['jobs'].append(job)
            known.add(sha)
            p.event(data, 'file-ready', number=job['number'])
        except (OSError, ValueError) as exc:
            data['source_notice'] = str(exc) if isinstance(exc, ValueError) else '文件仍在写入或暂不可读'
    data['observations'] = observations


def supply(data, folder, number, path):
    if (not data.get('sources') or not 1 <= number <= len(data['jobs'])
            or data['state'] in ('cancelled', 'complete') or data.get('room')):
        raise ValueError('计划不可补书或已绑定远端版本')
    job = data['jobs'][number-1]
    if job['state'] != 'blocked' or not job.get('missing'):
        raise ValueError('只能补入待补书项目')
    path = Path(path).expanduser().absolute()
    _root(path.parent)
    row = dict(title=path.stem, path=str(path), complete=True)
    for declared in data['sources'].get('catalog', []):
        if 'path' in declared and Path(declared['path']).expanduser().absolute() == path:
            row.update(declared, path=str(path), share=False, original=False)
            break
    replacement = _cache(data, folder, row, number)
    replacement['request'] = job['request']
    job.clear()
    job.update(replacement)
    p.event(data, 'supplied', number=number)
    return job
