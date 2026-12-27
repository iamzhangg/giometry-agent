"""Create-only SSH delivery for a private static reader. No sharing endpoint."""
import base64
import hashlib
import json
from pathlib import Path
import secrets
import shlex
import subprocess

import plans as p
from room_client import base_url, package_data, page_payload, publish, require, tutor


def _profile(path):
    profile = publish.ssh_profile(tutor.read(path))
    require(all(Path(profile[k]).is_absolute() for k in ('identity_file', 'reading_auth_file')),
            'SSH 密钥和阅读凭据需使用绝对路径')
    require(profile['root'].strip('/'), '请指定独立的站点目录')
    return profile


def initialize(data, config, folder):
    require(not data.get('room') and not data.get('site') and data['state'] == 'draft',
            '仅可为未绑定目标的草稿配置 SSH 私站')
    require(isinstance(config, dict) and config.get('kind') == 'ssh'
            and config.keys() <= {'kind', 'profile', 'original'}
            and isinstance(config.get('profile'), str) and isinstance(config.get('original', False), bool),
            'SSH 私站仅支持 kind、profile 和 original，不支持分享')
    path = Path(config['profile']).expanduser()
    require(path.is_absolute(), '请使用 SSH 配置文件的绝对路径')
    profile = _profile(path)
    data['site'] = dict(kind='ssh', profile=str(path), original=config.get('original', False),
                        base_url=base_url(profile['base_url']), binding=_binding(profile))


def _binding(profile):
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


# A harmless random probe confirms the URL points to this SSH destination.
# link() fails atomically if another writer has already claimed index.html.
SSH_PROGRAM = r"""
import base64, hashlib, json, os, re, sys, tempfile
from pathlib import Path

def check(ok):
    if not ok:
        raise ValueError('invalid or occupied destination')

x = json.load(sys.stdin)
root = Path(x['root'])
check(root.is_absolute() and root.is_dir() and root.resolve() == root and root.parent != root)
check(re.fullmatch(r'ga-[0-9a-f]{32}-[1-9][0-9]*', x['slug']))
check(re.fullmatch(r'[0-9a-f]{32}', x['nonce']))
check(re.fullmatch(r'[0-9a-f]{32}', x['proof']))
target = root / x['slug']
target.mkdir(exist_ok=True)
check(not target.is_symlink() and target.resolve() == target)
probe = target / ('probe-' + x['nonce'] + '.html')
entry = target / 'index.html'
check(not entry.is_symlink() and not probe.is_symlink())
if x['action'] == 'probe':
    if entry.exists():
        check(entry.is_file() and entry.stat().st_size == x['size']
              and hashlib.sha256(entry.read_bytes()).hexdigest() == x['sha256'])
        print('existing')
    else:
        # A lost probe response may leave an inert nonce. Never touch unrelated files.
        check(all(re.fullmatch(r'probe-[0-9a-f]{32}\.html', f.name) and f.is_file()
                  and not f.is_symlink() and f.stat().st_size == 32 and re.fullmatch(rb'[0-9a-f]{32}', f.read_bytes())
                  for f in target.iterdir()))
        with probe.open('xb') as stream:
            stream.write(x['proof'].encode())
        probe.chmod(0o644)
        print('ready')
elif x['action'] == 'reserve':
    check(probe.is_file() and probe.read_bytes() == x['proof'].encode())
    os.link(probe, entry)
else:
    check(probe.is_file() and probe.read_bytes() == x['proof'].encode())
    try:
        if x['action'] == 'commit':
            page = base64.b64decode(x['page'], validate=True)
            check(len(page) == x['size'] and hashlib.sha256(page).hexdigest() == x['sha256'])
            with tempfile.TemporaryDirectory(dir=target) as tmp:
                staged = Path(tmp) / 'page'
                with staged.open('xb') as out:
                    out.write(page)
                    out.flush()
                    os.fsync(out.fileno())
                staged.chmod(0o644)
                check(entry.samefile(probe) and entry.read_bytes() == x['proof'].encode())
                entry.unlink()
                os.link(staged, entry)
            print('created')
    finally:
        if entry.is_file() and entry.samefile(probe) and entry.read_bytes() == x['proof'].encode():
            entry.unlink()
        probe.unlink()
"""


def _ssh(profile, request):
    command = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'IdentitiesOnly=yes',
               '-o', 'ConnectTimeout=15', '-p', str(profile['port']), '-i', profile['identity_file'],
               profile['user'] + '@' + profile['host'], 'python3 -c ' + shlex.quote(SSH_PROGRAM)]
    result = subprocess.run(command, input=json.dumps(request).encode(), capture_output=True, timeout=90)
    require(result.returncode == 0, 'SSH 失败或目标已占用，未覆盖已有页面')
    return result.stdout.strip()


def _protected(url):
    require(publish.http(url)[0] in (401, 403), '无法确认私人访问保护，请立即检查站点权限')


def _verify(url, auth, page):
    for endpoint in (url, url + 'index.html'):
        _protected(endpoint)
        status, body, _ = publish.http(endpoint, headers=auth)
        require(status == 200 and body == page, '回读与验收版本不符，请检查目标内容和阅读权限')


def _check(current, data, job):
    if (current['epoch'] != data['epoch'] or current['state'] not in ('attention', 'active')
            or current.get('site') != data['site'] or current.get('room')
            or current['jobs'][job['number']-1] != job):
        raise p.Stopped('计划已停止或授权已变化')


def _send(folder, data, job):
    site = data['site']
    require(job.get('private_allowed') is True, '书源未获私人上传授权')
    require(not site['original'] or job.get('original_allowed') is True, '书源未获私人上传全文授权')
    profile = _profile(site['profile'])
    require(_binding(profile) == site['binding'] and base_url(profile['base_url']) == site['base_url'],
            'SSH 配置已变化，请恢复已确认的配置')
    number = job['number']
    key = f'ga-{folder.name}-{number}'
    path = folder / 'jobs' / str(number) / 'package'
    raw = (path / 'index.html').read_bytes()
    require(hashlib.sha256(raw).hexdigest() == job['checksum'], '本地学习包与验收回执不符')
    package = package_data(path, site['original'])
    checked = page_payload(raw)
    meta = package['book']['book']
    require(checked['book'] == package['book'] and meta['id'] == key
            and meta['source_sha256'] == job['sha'] and tutor.revision(package['book']) == job['revision']
            and (not site['original'] or checked['source_reader'] == package['source_reader']),
            '学习包或原文与已验收版本不符')
    page = publish.render(package, 'ssh-' + hashlib.sha256(site['base_url'].encode()).hexdigest()[:20])
    digest = hashlib.sha256(page).hexdigest()
    url = site['base_url'] + key + '/'
    auth = publish.basic_header(profile)
    _protected(url)
    _protected(url + 'index.html')
    request = dict(root=profile['root'], slug=key, size=len(page), sha256=digest,
                   nonce=secrets.token_hex(16), proof=secrets.token_hex(16))
    state = _ssh(profile, dict(request, action='probe'))
    require(state in (b'ready', b'existing'), '无法确认 SSH 站点状态')
    if state == b'ready':
        probe = url + 'probe-' + request['nonce'] + '.html'
        try:
            _protected(probe)
            code, body, _ = publish.http(probe, headers=auth)
            require(code == 200 and body == request['proof'].encode(), '阅读凭据或站点目录映射未通过验证')
            _ssh(profile, dict(request, action='reserve'))
            _verify(url, auth, request['proof'].encode())
            with p.lock(folder / 'state.lock', 30):
                _check(p.read(folder), data, job)
                try:
                    _ssh(profile, dict(request, action='commit', page=base64.b64encode(page).decode()))
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    # The write may have succeeded despite a lost response. Check HTTPS before retrying.
                    pass
        except Exception:
            try:
                _ssh(profile, dict(request, action='cleanup'))
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
            raise
    _verify(url, auth, page)
    return dict(state='verified', url=url, sha256=digest, checked=p.stamp())


def deliver(folder, number=None):
    """Caller holds run.lock. Only deliver checked local work to the bound site."""
    data = p.read(folder)
    require(data.get('site', {}).get('kind') == 'ssh' and not data.get('room')
            and data['state'] in ('active', 'attention'), '请先确认 SSH 私站计划未暂停或取消')
    jobs = [j for j in data['jobs'] if p.needs_delivery(j) and (number is None or j['number'] == number)]
    require(jobs, '没有符合条件的待投递成果')
    for job in jobs:
        try:
            result = _send(folder, data, job)
        except p.Stopped:
            raise
        except Exception as exc:
            message = str(exc) if type(exc) is ValueError else 'SSH 或 HTTPS 校验失败，请核对网络、权限和目标'
            result = dict(state='failed', error=message[:160] + '。本地成果已保留，可从 entry 手动交付')
        with p.edit(folder) as current:
            _check(current, data, job)
            current['jobs'][job['number']-1]['remote'] = result
            p.event(current, 'private_' + result['state'], number=job['number'])
            p.settle(current)
        if result['state'] == 'failed':
            raise RuntimeError(result['error'])
