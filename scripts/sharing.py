"""Reconcile or submit a single, independently authorized sharing decision."""
import hashlib
import re
import secrets
import time

import plans as p
import timing
import room_client as room
from hosting_common import page_payload, require, share_evidence


def verdict(folder, job, policy, latest):
    if job['number'] not in policy['allowed']:
        return 'private', '未列入本次批准的书单'
    if latest.get('duplicate'):
        return 'private', '账号下存在相同来源或内容的在架作品或禁发记录'
    if policy['mode'] == 'review':
        return 'review', '请预览当前版本并由本人决定'
    if policy['mode'] == 'conditional' and policy.get('original') is not False:
        return 'private', '条件分享要求私人版不附原书全文'
    evidence = job.get('receipt', {})
    lessons = evidence.get('lessons', 0)
    verified = {v['width'] for v in evidence.get('verification', [])
                if v.get('resumed') is True and v.get('checks') == v.get('lessons') == lessons}
    if (not evidence.get('source_checked') or not lessons or evidence.get('warnings') != []
            or not {1440, 390} <= verified or latest.get('duplicate') is not False):
        return 'uncertain', '来源、抽取警告、双端验收或重复检查仍需核实'
    if policy['mode'] in ('auto', 'conditional'):
        return 'share', '已匹配批准书目，来源及双端学习流程验收通过，未发现账号内重复'
    require(policy['mode'] == 'autonomous', '未知策略')
    # Use the exact page previously checked. No additional model calls or book text in the reason.
    try:
        raw = (folder / 'jobs' / str(job['number']) / 'package/index.html').read_bytes()
    except OSError:
        return 'uncertain', '缺少原验收包，无法复核教学依据'
    if hashlib.sha256(raw).hexdigest() != job['checksum']:
        return 'uncertain', '本地包已发生变化，无法复核教学依据'
    book = page_payload(raw)['book']
    if len(book['lessons']) != lessons:
        return 'uncertain', '验收讲次不一致'
    return share_evidence(book, autonomous=True)


def _receipt(profile, job, result):
    state = result['state']
    require(state in ('review', 'shared', 'withdrawn', 'rejected', 'expired', 'private', 'observed', 'stale'),
            '尚无可确认的分享回执')
    require(result.get('sha256', job['remote']['sha256']) == job['remote']['sha256'], '分享版本不符')
    saved = {k: result[k] for k in ('state', 'version', 'key', 'reason', 'share_id', 'expires') if k in result}
    if state == 'shared':
        ident = result['share_id']
        require(re.fullmatch('[0-9a-f]{32}', ident), '分享编号不符')
        saved['url'] = profile['base_url'] + 'shared/' + ident + '/'
    return saved


def _check(current, data):
    if current['epoch'] != data['epoch'] or current['state'] not in ('complete', 'attention', 'active'):
        raise p.Stopped('计划状态已变化')


def _one(folder, data, profile, job, policy, retry, automatic):
    route = 'agent/jobs/' + str(job['number'])
    old = job.get('sharing', {})
    latest = room._request(profile, route + '/decision')
    if latest['state'] != 'none' and not (
            retry and latest['state'] in ('observed', 'stale', 'private', 'expired')
            and latest.get('version') != policy['version']):
        return _receipt(profile, job, latest)
    if not retry:
        require(old.get('state') not in ('shared', 'withdrawn', 'rejected'), '未找到历史记录')
        return dict(state='failed', reason='尚未提交分享决定')
    if automatic and old.get('version') != policy['version']:
        return dict(state='stale', reason='策略已变化，请核对后单独处理')
    key = old.get('key') if (old.get('version') == policy['version']
                             and old.get('claim_deadline', 0) > time.time()) else None
    choice, why = verdict(folder, job, policy, latest)
    if key and (old.get('verdict'), old.get('rationale')) != (choice, why):
        return dict(state='stale', reason='决定依据已改变，请重新核对策略')
    request = dict(version=policy['version'], key=key or secrets.token_hex(16), sha256=job['remote']['sha256'])
    with p.edit(folder) as current:
        _check(current, data)
        current['jobs'][job['number']-1]['sharing'] = dict(
            **request, state='pending', verdict=choice, rationale=why, mode=policy['mode'],
            claim_deadline=old['claim_deadline'] if key else time.time() + 300)
    claim = room._request(profile, route + '/share-claim', request)
    with p.lock(folder / 'state.lock', 30):
        _check(p.read(folder), data)
        try:
            result = room._request(profile, route + '/decision', dict(
                **request, lease=claim['lease'], seq=claim['seq'], verdict=choice, reason=why))
        except RuntimeError:
            result = room._request(profile, route + '/decision')
    require(result.get('key') == request['key'], '分享操作未确认')
    return _receipt(profile, job, result)


def process(folder, number=None, *, retry=False, automatic=False):
    """Caller holds run.lock. A read-only refresh never creates a sharing operation."""
    data = p.read(folder)
    require(data.get('room') and data['state'] in ('active', 'attention', 'complete'), '未配对或计划已停止')
    require(not retry or number is not None, '补分享需指定单本序号')
    jobs = [j for j in data['jobs'] if j.get('remote', {}).get('state') == 'verified'
            and (number is None and 'sharing' in j or j['number'] == number)]
    require(jobs, '没有可核对的私人交付')
    for job in jobs:
        require(data['room'].get('sharing', True) and job.get('share_allowed', True), '站点或书源未授权分享')
        require(timing.due(data, job, p.clock(), 'public'), '未到广场上架时间')
        try:
            profile = room._profile(folder, data)
            status = room.status(folder, data, active=True)
            policy = status.get('policy')
            if not policy or policy['mode'] == 'never':
                if not automatic:
                    raise p.Stopped('当前未授权分享，请到书屋核对历史记录')
                result = dict(state='private', reason='当前未授权分享')
            else:
                require(status['version'] == policy['version'], '规则版本不符')
                result = _one(folder, data, profile, job, dict(policy, original=status['original']), retry, automatic)
        except p.Stopped:
            raise
        except Exception:
            if not retry:
                raise RuntimeError('查询分享回执失败，原记录已保留') from None
            result = dict(state='failed', reason='分享未确认，请核对规则、空间和网络后仅重试分享')
        with p.edit(folder) as current:
            _check(current, data)
            item = current['jobs'][job['number']-1]
            previous = item.get('sharing', {})
            if result['state'] == 'failed' and previous.get('state') in ('shared', 'withdrawn', 'rejected'):
                raise RuntimeError('未能核对历史结果，原记录已保留')
            saved = {k: previous[k] for k in ('key', 'version', 'verdict', 'mode', 'rationale', 'claim_deadline')
                     if k in previous}
            item['sharing'] = dict(saved, **result, checked=p.stamp())
            p.event(current, 'sharing_' + result['state'], number=job['number'])
            p.settle(current)
