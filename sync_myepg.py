"""MyEPG XMLTV -> EPG 결과 XML 동기화.

기존 결과물(template)의 채널 목록/순서/아이콘은 그대로 두고,
programme(편성표)만 MyEPG XMLTV 기준으로 다시 채운다.

- 실패하면 기존 결과 XML을 건드리지 않는다.
- 원본이 바뀌지 않았으면 SKIP 한다.
- 동시 실행을 막는다.
"""

import copy
import difflib
import hashlib
import json
import os
import re
import shutil
import threading
import time
import traceback
from collections import defaultdict
from datetime import datetime

import requests
from lxml import etree as ET

from plugin import F
from .setup import P

logger = P.logger

TARGETS = {
    'hdhomerun': 'xmltv_hdhomerun.xml',
    'alive': 'xmltv_alive.xml',
    'alive_all': 'xmltv_alive_all.xml',
}

# myepg 플러그인이 만드는 XMLTV 후보 경로 (설치 폴더명이 달라도 찾도록)
DEFAULT_SOURCE_CANDIDATES = [
    '/data/plugins/myepg/file/xmltv.xml',
    '/data/plugins/myepg_t/file/xmltv.xml',
    '/data/xmltv/xmltv.xml',
]
DEFAULT_TEMPLATE_DIR = '/data/xmltv'
DEFAULT_OUTPUT_DIR = '/data/xmltv'
DEFAULT_STATE_PATH = '/data/xmltv/.myepg_sync_state.json'
DEFAULT_LOCK_PATH = '/data/xmltv/.epg_sync.lock'

BUILTIN_ALIASES = {
    '1TV': ['KBS1', 'KBS 1TV', 'KBS1TV'],
    '2TV': ['KBS2', 'KBS 2TV', 'KBS2TV'],
    'EBS': ['EBS1', 'EBS 1TV', 'EBS1TV'],
    'EBS2': ['EBS2', 'EBS 2TV', 'EBS2TV'],
    'OBS': ['OBS', 'OBS경인TV', 'OBS 경인TV'],
    'SBS': ['SBS', 'SBS TV'],
    'MBC': ['MBC', 'MBC TV'],
    'KBS1': ['KBS 1TV', 'KBS1TV'],
    'KBS2': ['KBS 2TV', 'KBS2TV'],
    'MBC every1': ['MBC every1', 'MBC에브리원'],
    'MBC M': ['MBC M', 'MBC뮤직'],
    'MBC DRAMA': ['MBC DRAMA', 'MBC드라마'],
    'JTBC2': ['JTBC2', 'JTBC 2'],
    'JTBC4': ['JTBC4', 'JTBC 4'],
}


def _setting(key, default=''):
    try:
        value = P.ModelSetting.get(key)
        if value is None or value == '':
            return default
        return value
    except Exception:
        return default


def _setting_bool(key, default=False):
    try:
        value = P.ModelSetting.get(key)
        if value is None:
            return default
        return str(value).lower() in ('true', '1', 'y', 'yes', 'on')
    except Exception:
        return default


def _setting_float(key, default=0.5):
    try:
        return float(_setting(key, str(default)))
    except Exception:
        return default


_WORD_REPLACEMENTS = (
    ('홈쇼핑', 'homeshopping'),
    ('스토리', 'story'),
    ('스포츠', 'sport'),
    ('드라마', 'drama'),
    ('플레이', 'play'),
    ('플러스', 'plus'),
    ('무비', 'movie'),
    ('시네마', 'cinema'),
    ('뮤직', 'music'),
    ('쇼핑', 'shopping'),
    ('샵', 'shop'),
    ('키즈', 'kids'),
    ('라이프', 'life'),
    ('스타', 'star'),
    ('패션', 'fashion'),
    ('골프', 'golf'),
    ('트래블', 'travel'),
    ('채널', 'channel'),
)


def _norm_basic(name):
    if not name:
        return ''
    value = str(name).strip().lower()
    value = re.sub(r'[\s\-_./()\[\]·]+', '', value)
    for suffix in ('fhd', 'uhd', 'hd'):
        if value.endswith(suffix) and len(value) > len(suffix):
            value = value[:-len(suffix)]
            break
    return value


def _norm(name):
    if not name:
        return ''
    value = str(name).strip().lower()
    value = value.replace('＋', '+').replace('+', 'plus')
    for korean, english in _WORD_REPLACEMENTS:
        value = value.replace(korean, english)
    value = value.replace('movies', 'movie').replace('sports', 'sport').replace('dramas', 'drama')
    value = re.sub(r'[\s\-_./()\[\]·]+', '', value)
    for suffix in ('fhd', 'uhd', 'hd'):
        if value.endswith(suffix) and len(value) > len(suffix):
            value = value[:-len(suffix)]
            break
    return value


def _name_keys(name):
    keys = []
    for key in (_norm(name), _norm_basic(name)):
        if key and key not in keys:
            keys.append(key)
    return keys


def _is_channel_number(name):
    """채널 번호(14, 14.1, '채널 7')처럼 이름이 아닌 값을 걸러낸다.

    epg2xml은 display-name에 채널 번호를 함께 넣는다. 이 값을 이름처럼 쓰면
    서로 다른 편성표의 같은 번호끼리(예: hdhomerun 14번 KBS1 <-> KT 14번 홈&쇼핑)
    잘못 연결되므로 매칭 대상에서 제외한다.
    """
    text = str(name or '').strip()
    if not text:
        return True
    if text.lower() in ('unknown', 'none', 'null', '0'):
        return True
    if re.fullmatch(r'[\d.\-~]+', text):
        return True
    if re.fullmatch(r'(?:ch|channel|채널|program|방송)?\s*[\d.\-~]+', text, re.I):
        return True
    return _norm(text).isdigit()


def _load_aliases(path):
    aliases = {k: list(v) for k, v in BUILTIN_ALIASES.items()}
    try:
        if path and os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as fp:
                data = json.load(fp)
            if isinstance(data, dict):
                for key, values in data.items():
                    if isinstance(values, str):
                        values = [values]
                    if not isinstance(values, list):
                        continue
                    bucket = aliases.setdefault(str(key), [])
                    for value in values:
                        if value not in bucket:
                            bucket.append(value)
    except Exception:
        logger.exception('[EPG-SYNC] alias load failed: %s', path)

    lookup = {}
    for key, values in aliases.items():
        nk = _norm(key)
        for value in values:
            nv = _norm(value)
            if not nk or not nv:
                continue
            lookup.setdefault(nk, set()).add(nv)
            lookup.setdefault(nv, set()).add(nk)
    return aliases, lookup


def _parse_xml_bytes(data):
    parser = ET.XMLParser(recover=True, huge_tree=True)
    return ET.fromstring(data, parser=parser)


def _parse_xml_file(path):
    parser = ET.XMLParser(recover=True, huge_tree=True)
    return ET.parse(path, parser=parser)


def _resolve_source_path():
    explicit = (_setting('xml_source_path', '') or '').strip()
    if explicit:
        return explicit
    existing = [p for p in DEFAULT_SOURCE_CANDIDATES if os.path.exists(p)]
    if not existing:
        return ''
    existing.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return existing[0]


def _read_source():
    url = (_setting('xml_source_url', '') or '').strip()
    if url:
        response = requests.get(url, timeout=120)
        response.raise_for_status()
        data = response.content
        return data, {'type': 'url', 'url': url, 'size': len(data)}

    path = _resolve_source_path()
    if not path or not os.path.exists(path):
        raise FileNotFoundError(
            'MyEPG XMLTV source not found. candidates: ' + ', '.join(DEFAULT_SOURCE_CANDIDATES)
        )

    # myepg가 파일을 쓰는 도중에 읽으면 반쪽짜리 XML을 읽을 수 있다.
    # 읽기 전/후 크기와 mtime이 같을 때만 정상으로 본다.
    data = None
    stat = None
    for attempt in range(3):
        stat1 = os.stat(path)
        with open(path, 'rb') as fp:
            data = fp.read()
        stat2 = os.stat(path)
        if stat1.st_size == stat2.st_size and stat1.st_mtime_ns == stat2.st_mtime_ns:
            stat = stat2
            break
        logger.info('[EPG-SYNC] source is being written, retry %s/3', attempt + 1)
        time.sleep(5)
    if stat is None:
        raise RuntimeError('source file is being written by myepg (unstable)')

    return data, {'type': 'file', 'path': path, 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns}


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _source_index(root):
    by_id = {}
    by_name = {}
    programmes = defaultdict(list)

    for channel in root.findall('channel'):
        cid = channel.get('id')
        if not cid:
            continue
        by_id[cid] = channel
        # 실제 표시 이름만 이름 매칭에 사용한다. 채널 번호와 id는 이름이 아니므로
        # 넣지 않는다. (번호끼리 잘못 연결되는 것을 막는다)
        for display in channel.findall('display-name'):
            if not display.text or not display.text.strip():
                continue
            name = display.text.strip()
            if _is_channel_number(name):
                continue
            for key in _name_keys(name):
                if key and key not in by_name:
                    by_name[key] = channel

    for programme in root.findall('programme'):
        programmes[programme.get('channel')].append(programme)

    return by_id, by_name, programmes


def _hdhomerun_map():
    result = {}
    for module_name in ('hdhomerun', 'hdhomerun_ff'):
        try:
            module = __import__(f'{module_name}.model', fromlist=['model'])
            # hdhomerun_ff 계열: ChannelStore(SQLite, dict) 지원
            if hasattr(module, 'ChannelStore'):
                with F.app.app_context():
                    channels = module.ChannelStore().list_channels()
                for channel in channels or []:
                    if isinstance(channel, dict):
                        cid = channel.get('channel_id') or channel.get('id')
                    else:
                        cid = getattr(channel, 'channel_id', None) or getattr(channel, 'id', None)
                    if cid:
                        result[str(cid)] = channel
                if result:
                    return result
            # 원본 hdhomerun 플러그인: ModelHDHomerunChannel 지원
            if hasattr(module, 'ModelHDHomerunChannel'):
                model = getattr(module, 'ModelHDHomerunChannel')
                with F.app.app_context():
                    channels = model.channel_list()
                for channel in channels or []:
                    cid = getattr(channel, 'id', None) or getattr(channel, 'channel_id', None)
                    if cid:
                        result[str(cid)] = channel
                if result:
                    return result
        except Exception:
            continue
    logger.debug('[EPG-SYNC] hdhomerun channel map not available')
    return result


def _extra_candidates(target, template_channel, hdhr_map):
    if target != 'hdhomerun':
        return []
    channel = hdhr_map.get(str(template_channel.get('id')))
    if channel is None:
        return []
    if isinstance(channel, dict):
        keys = ('epg_channel_name', 'name', 'broadcast_name', 'name_override',
                'match_epg_name', 'for_epg_name', 'scan_name')
    else:
        keys = ('match_epg_name', 'for_epg_name', 'scan_name')
    values = []
    for attr in keys:
        value = channel.get(attr) if isinstance(channel, dict) else getattr(channel, attr, None)
        if value and str(value) not in values:
            values.append(str(value))
    return values


def _source_primary_name(channel):
    """myepg 채널의 대표 이름(채널 번호 접두어 없는 깨끗한 이름 우선)."""
    texts = []
    for display in channel.findall('display-name'):
        if display.text and display.text.strip():
            texts.append(display.text.strip())
    if not texts:
        return ''
    for text in texts:
        if not _is_channel_number(text) and not re.match(r'^\d+(?:\.\d+)?\s+', text):
            return text
    for text in texts:
        if not _is_channel_number(text):
            return re.sub(r'^\d+(?:\.\d+)?\s+', '', text).strip() or text
    return texts[0]


def _match_channel(template_channel, source_by_name, alias_lookup, extras, source_keys):
    candidates = []
    # 1순위: 템플릿의 실제 표시 이름
    for display in template_channel.findall('display-name'):
        if display.text and display.text.strip():
            candidates.append(display.text.strip())
    # 2순위: hdhomerun 쪽에서 알고 있는 EPG 이름 / 스캔 이름
    for extra in extras:
        if extra not in candidates:
            candidates.append(extra)
    # 3순위: 템플릿 id. 단, 숫자(채널 번호)는 이름이 아니므로 제외한다.
    cid = template_channel.get('id')
    if cid and not _is_channel_number(cid) and cid not in candidates:
        candidates.append(str(cid))

    # 1) 표기 정규화(한글/영문 단어, +/플러스 등) 후 정확 매칭
    for candidate in candidates:
        for key in _name_keys(candidate):
            if not key:
                continue
            if key in source_by_name:
                return source_by_name[key]
            for alias in alias_lookup.get(key, ()):
                if alias in source_by_name:
                    return source_by_name[alias]
        for alias in alias_lookup.get(_norm(candidate), ()):
            if alias in source_by_name:
                return source_by_name[alias]

    # 2) 접두어 매칭: 8자 스캔명이 잘린 경우 (예: 소상공인시 -> 소상공인시장TV)
    for candidate in candidates:
        if cid and candidate == str(cid):
            continue
        for key in _name_keys(candidate):
            if len(key) < 3:
                continue
            hits = [src_key for src_key in source_keys if src_key.startswith(key)]
            if hits:
                return source_by_name[min(hits, key=len)]

    # 3) 유사도 매칭: 표기가 조금 다른 경우 (예: 현대홈플러 -> 현대홈쇼핑플러스)
    best_key = None
    best_score = 0.0
    second_score = 0.0
    for candidate in candidates:
        if cid and candidate == str(cid):
            continue
        for key in _name_keys(candidate):
            if len(key) < 3:
                continue
            for src_key in source_keys:
                if not src_key or src_key[0] != key[0]:
                    continue
                if abs(len(key) - len(src_key)) > max(len(key), len(src_key)) * 0.7:
                    continue
                score = difflib.SequenceMatcher(None, key, src_key).ratio()
                if score > best_score:
                    second_score = best_score
                    best_score = score
                    best_key = src_key
                elif score > second_score:
                    second_score = score
    if best_key is not None and best_score >= 0.72 and (best_score - second_score) >= 0.03:
        return source_by_name[best_key]
    return None


def _apply_hdhomerun_names(name_updates):
    """매칭된 myepg 이름을 hdhomerun 채널 DB의 epg_channel_name에 자동 반영."""
    if not name_updates:
        return 0
    try:
        import hdhomerun.model as hr_model
        if not hasattr(hr_model, 'ChannelStore'):
            return 0
        with F.app.app_context():
            store = hr_model.ChannelStore()
            channels = {str(c.get('channel_id')): c for c in store.list_channels()}
            count = 0
            for cid, name in name_updates.items():
                if cid not in channels or not name:
                    continue
                row = channels[cid]
                if row.get('epg_channel_id') == cid and row.get('epg_channel_name') == name:
                    continue
                try:
                    store.set_epg(cid, cid, name)
                    count += 1
                except Exception:
                    logger.warning('[EPG-SYNC] failed to update hdhomerun channel %s', cid)
            return count
    except Exception:
        logger.warning('[EPG-SYNC] hdhomerun channel name update skipped')
        logger.debug('[EPG-SYNC] %s', traceback.format_exc())
        return 0


def _programme_start(programme):
    return (programme.get('start') or '')[:14]


def _programme_title(programme):
    title = programme.find('title')
    return (title.text or '') if title is not None else ''


def _build_target_tree(target, template_path, source_by_name, source_programmes,
                       alias_lookup, hdhr_map, min_ratio, name_updates=None):
    if not os.path.exists(template_path):
        raise FileNotFoundError(f'template not found: {template_path}')

    tree = _parse_xml_file(template_path)
    root = tree.getroot()

    for old in list(root.findall('programme')):
        root.remove(old)

    template_channels = root.findall('channel')
    channel_order = {str(ch.get('id')): idx for idx, ch in enumerate(template_channels)}
    source_keys = list(source_by_name.keys())

    matched = 0
    unmatched = []
    output_programmes = []
    seen = set()

    for template_channel in template_channels:
        extras = _extra_candidates(target, template_channel, hdhr_map)
        source_channel = _match_channel(template_channel, source_by_name, alias_lookup, extras, source_keys)
        if source_channel is None:
            name = template_channel.findtext('display-name') or template_channel.get('id')
            unmatched.append(str(name))
            continue
        matched += 1
        if target == 'hdhomerun' and name_updates is not None:
            source_name = _source_primary_name(source_channel)
            if source_name:
                displays = template_channel.findall('display-name')
                if displays:
                    displays[0].text = source_name
                else:
                    display = ET.SubElement(template_channel, 'display-name')
                    display.text = source_name
                name_updates[str(template_channel.get('id'))] = source_name
        source_id = source_channel.get('id')
        for programme in source_programmes.get(source_id, []):
            new_programme = copy.deepcopy(programme)
            new_programme.set('channel', str(template_channel.get('id')))
            key = (
                new_programme.get('channel'),
                new_programme.get('start'),
                new_programme.get('stop'),
                _programme_title(new_programme),
            )
            if key in seen:
                continue
            seen.add(key)
            output_programmes.append(new_programme)

    total = len(template_channels)
    if total == 0:
        raise RuntimeError(f'{target}: template has no channel')
    if matched == 0:
        raise RuntimeError(f'{target}: no channel matched')
    ratio = matched / total
    effective_min = min(min_ratio, 0.3) if target == 'hdhomerun' else min_ratio
    if ratio < effective_min:
        raise RuntimeError(
            f'{target}: matched {matched}/{total} channels '
            f'({ratio:.0%}) below minimum {effective_min:.0%}'
        )
    if ratio < min_ratio:
        logger.warning('[EPG-SYNC] %s matched %s/%s (%.0f%%) below configured %.0f%%; accepted',
                       target, matched, total, ratio * 100, min_ratio * 100)
    if not output_programmes:
        raise RuntimeError(f'{target}: matched channels but no programme')

    output_programmes.sort(key=lambda p: (
        _programme_start(p),
        channel_order.get(str(p.get('channel')), 99999),
    ))
    # programme 은 channel 뒤에 오도록 정렬해 둔다.
    for programme in output_programmes:
        root.append(programme)

    if unmatched:
        logger.warning('[EPG-SYNC] %s unmatched(%s): %s',
                       target, len(unmatched), ', '.join(unmatched[:40]))

    return tree, matched, total, len(output_programmes), unmatched


def _atomic_write(tree, path):
    tmp_path = f'{path}.tmp'
    tree.write(tmp_path, pretty_print=True, xml_declaration=True, encoding='utf-8')
    _parse_xml_file(tmp_path)  # 결과 검증
    return tmp_path


def _backup_and_replace(tmp_path, path):
    if os.path.exists(path):
        backup = f'{path}.last_good'
        try:
            shutil.copy2(path, backup)
        except Exception:
            logger.exception('[EPG-SYNC] backup failed: %s', path)
    os.replace(tmp_path, path)


class SyncMyEPG(object):
    _lock = threading.Lock()

    @classmethod
    def run(cls, force=False, only=None):
        if not cls._lock.acquire(blocking=False):
            logger.info('[EPG-SYNC] SKIP already running')
            return {'ret': 'skip', 'msg': 'already running'}

        try:
            return cls._run(force=force, only=only)
        finally:
            cls._lock.release()

    @classmethod
    def _run(cls, force=False, only=None):
        started = datetime.now()
        logger.info('[EPG-SYNC] START force=%s only=%s', force, only)

        lock_file = None
        try:
            lock_path = _setting('xml_lock_path', DEFAULT_LOCK_PATH)
            if lock_path:
                os.makedirs(os.path.dirname(lock_path), exist_ok=True)
                lock_file = open(lock_path, 'a+')
                try:
                    import fcntl
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except ImportError:
                    pass
                except BlockingIOError:
                    logger.info('[EPG-SYNC] SKIP another process is running')
                    return {'ret': 'skip', 'msg': 'another sync is already running'}

            source_data, source_meta = _read_source()
            source_hash = _sha256(source_data)
            source_meta['sha256'] = source_hash
            source_size = source_meta.get('size', len(source_data))

            output_dir = _setting('xml_output_dir', DEFAULT_OUTPUT_DIR)
            template_dir = _setting('xml_template_dir', DEFAULT_TEMPLATE_DIR)
            state_path = _setting('xml_state_path', DEFAULT_STATE_PATH)
            targets = [only] if only in TARGETS else list(TARGETS.keys())

            state = {}
            if state_path and os.path.exists(state_path):
                try:
                    with open(state_path, 'r', encoding='utf-8') as fp:
                        state = json.load(fp)
                except Exception:
                    state = {}

            all_exist = all(
                os.path.exists(os.path.join(output_dir, TARGETS[target]))
                for target in targets
            )
            previous_sig = state.get('last_source_sig') or {}
            unchanged = (
                previous_sig.get('sha256') == source_hash
                and previous_sig.get('size') == source_size
            )
            if not force and unchanged and all_exist:
                message = f'unchanged source ({source_size} bytes)'
                logger.info('[EPG-SYNC] SKIP %s', message)
                return {'ret': 'skip', 'msg': message, 'source': source_meta}

            source_root = _parse_xml_bytes(source_data)
            source_by_id, source_by_name, source_programmes = _source_index(source_root)
            programme_count = sum(len(v) for v in source_programmes.values())
            logger.info('[EPG-SYNC] source channels=%s programmes=%s',
                        len(source_by_id), programme_count)
            if not source_by_id or not programme_count:
                raise RuntimeError('source XMLTV has no channel/programme')

            alias_path = _setting(
                'xml_alias_path',
                os.path.join(os.path.dirname(__file__), 'files', 'channel_aliases.json'),
            )
            _, alias_lookup = _load_aliases(alias_path)
            hdhr_map = _hdhomerun_map()
            min_ratio = _setting_float('xml_min_match_ratio', 0.5)

            prepared = []
            summaries = []
            details = {}
            hdhr_name_updates = {}
            for target in targets:
                filename = TARGETS[target]
                template_path = os.path.join(template_dir, f'{filename}.tpl')
                if not os.path.exists(template_path):
                    fallback = os.path.join(output_dir, filename)
                    if os.path.exists(fallback):
                        template_path = fallback
                    else:
                        raise FileNotFoundError(f'{target}: template missing ({template_path})')

                tree, matched, total, count, unmatched = _build_target_tree(
                    target, template_path, source_by_name, source_programmes,
                    alias_lookup, hdhr_map, min_ratio,
                    name_updates=hdhr_name_updates if target == 'hdhomerun' else None,
                )
                output_path = os.path.join(output_dir, filename)
                prepared.append((_atomic_write(tree, output_path), output_path))
                summaries.append(f'{filename}({matched}ch/{count}p)')
                details[target] = {
                    'matched': matched,
                    'total': total,
                    'programmes': count,
                    'unmatched': unmatched,
                }

            # 모든 대상 생성이 성공한 뒤에만 실제 파일을 교체한다.
            for tmp_path, output_path in prepared:
                _backup_and_replace(tmp_path, output_path)

            updated_names = _apply_hdhomerun_names(hdhr_name_updates)
            if updated_names:
                logger.info('[EPG-SYNC] hdhomerun channel names updated: %s', updated_names)

            now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            state.update({
                'last_source_sig': {
                    'size': source_size,
                    'mtime_ns': source_meta.get('mtime_ns'),
                    'sha256': source_hash,
                },
                'last_source': source_meta,
                'last_synced_at': now,
                'last_summary': ', '.join(summaries),
                'last_details': details,
            })
            if state_path:
                os.makedirs(os.path.dirname(state_path), exist_ok=True)
                tmp_state = f'{state_path}.tmp'
                with open(tmp_state, 'w', encoding='utf-8') as fp:
                    json.dump(state, fp, ensure_ascii=False, indent=2)
                os.replace(tmp_state, state_path)

            for target in targets:
                P.ModelSetting.set(f'xml_updated_{target}', now)

            elapsed = (datetime.now() - started).total_seconds()
            logger.info('[EPG-SYNC] SUCCESS %.1fs %s', elapsed, ', '.join(summaries))
            return {
                'ret': 'success',
                'msg': ', '.join(summaries),
                'summary': ', '.join(summaries),
                'details': details,
                'source': source_meta,
                'elapsed': elapsed,
            }

        except Exception as exc:
            logger.error('[EPG-SYNC] FAIL %s', exc)
            logger.error(traceback.format_exc())
            return {'ret': 'fail', 'msg': str(exc)}
        finally:
            try:
                if lock_file is not None:
                    lock_file.close()
            except Exception:
                pass

    @classmethod
    def output_path(cls, target):
        filename = TARGETS.get(target)
        if not filename:
            return None
        return os.path.join(_setting('xml_output_dir', DEFAULT_OUTPUT_DIR), filename)

    @classmethod
    def get_status(cls):
        output_dir = _setting('xml_output_dir', DEFAULT_OUTPUT_DIR)
        state_path = _setting('xml_state_path', DEFAULT_STATE_PATH)
        source_path = _resolve_source_path()

        state = {}
        if state_path and os.path.exists(state_path):
            try:
                with open(state_path, 'r', encoding='utf-8') as fp:
                    state = json.load(fp)
            except Exception:
                state = {}

        files = {}
        for target, filename in TARGETS.items():
            path = os.path.join(output_dir, filename)
            if os.path.exists(path):
                stat = os.stat(path)
                files[target] = {
                    'path': path,
                    'exists': True,
                    'size': stat.st_size,
                    'mtime': datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
                }
            else:
                files[target] = {'path': path, 'exists': False}

        source = {'path': source_path, 'exists': bool(source_path) and os.path.exists(source_path)}
        if source['exists']:
            stat = os.stat(source_path)
            source.update({
                'size': stat.st_size,
                'mtime': datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
            })

        return {'state': state, 'files': files, 'source': source}
