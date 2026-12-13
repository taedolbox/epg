# -*- coding: utf-8 -*-
"""hdhomerun_ff 설정 화면의 '지금 방송'이 어느 채널 편성표인지 추적한다.

hdhomerun_ff 는 EPG 플러그인 결과를 직접 쓰지 않고, 설정에 저장한 XMLTV 주소를
따로 내려받아 /data/hdhomerun_ff/epg/ 에 캐시한다. 그래서 EPG 플러그인 결과를
아무리 다시 만들어도 hdhomerun_ff 캐시가 예전 파일이면 화면에는 예전 편성이
그대로 보인다. 이 도구는 그 사슬을 한 번에 확인한다.

사용:
    docker exec -it ff python3 /data/plugins/epg/tools/diag_hdhr_epg.py
"""
import glob
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter

DB_PATH = os.environ.get('HDHOMERUN_FF_DB_PATH', '/data/db/hdhomerun_ff.db')
EPG_DIR = os.environ.get('HDHOMERUN_FF_EPG_DIR', '/data/hdhomerun_ff/epg')
SOURCE_PATH = os.environ.get('DIAG_SOURCE', '/data/plugins/myepg/file/xmltv.xml')
PLUGIN_OUTPUT = os.environ.get('DIAG_PLUGIN_OUTPUT', '/data/xmltv/xmltv_hdhomerun.xml')


def norm(name):
    if not name:
        return ''
    value = str(name).strip().lower()
    value = re.sub(r'[\s\-_./()\[\]]+', '', value)
    for suffix in ('fhd', 'uhd', 'hd'):
        if value.endswith(suffix) and len(value) > len(suffix):
            value = value[:-len(suffix)]
            break
    return value


def similar(left, right):
    """정규화된 두 이름이 같은 채널의 표기 차이로 볼 수 있는지."""
    if not left or not right:
        return False
    if left == right or left in right or right in left:
        return True
    common = 0
    for char_a, char_b in zip(left, right):
        if char_a != char_b:
            break
        common += 1
    return common >= 2


def is_channel_number(name):
    text = str(name or '').strip()
    if not text:
        return True
    if text.lower() in ('unknown', 'none', 'null', '0'):
        return True
    if re.fullmatch(r'[\d.\-~]+', text):
        return True
    if re.fullmatch(r'(?:ch|channel|채널|program|방송)?\s*[\d.\-~]+', text, re.I):
        return True
    return norm(text).isdigit()


def entries(path):
    depth = 0
    root = None
    for event, element in ET.iterparse(path, events=('start', 'end')):
        if event == 'start':
            depth += 1
            if root is None:
                root = element
            continue
        if depth == 2:
            yield element
            if root is not None:
                root.remove(element)
        depth -= 1


def fmt_time(timestamp):
    return time.strftime('%m-%d %H:%M', time.localtime(timestamp))


def parse_start(value):
    text = (value or '').strip()
    for pattern in ('%Y%m%d%H%M%S %z', '%Y%m%d%H%M%S'):
        try:
            return int(time.mktime(time.strptime(text, pattern)))
        except ValueError:
            continue
    return None


def read_source(path):
    """원본(EPG 공급처) 채널 이름과 (시작시각, 제목) 지문을 만든다."""
    names = {}
    votes = {}
    if not os.path.isfile(path):
        return names, votes
    for element in entries(path):
        tag = element.tag.rsplit('}', 1)[-1]
        if tag == 'channel':
            cid = element.get('id') or ''
            if not cid:
                continue
            collected = []
            for child in element:
                if child.tag.rsplit('}', 1)[-1] != 'display-name':
                    continue
                text = ' '.join(''.join(child.itertext()).split())
                if text and not is_channel_number(text) and text not in collected:
                    collected.append(text)
            names[cid] = collected
        elif tag == 'programme':
            cid = element.get('channel') or ''
            start = (element.get('start') or '').strip()[:14]
            if not cid or len(start) < 14:
                continue
            title = ''
            for child in element:
                if child.tag.rsplit('}', 1)[-1] == 'title':
                    title = ' '.join(''.join(child.itertext()).split())
                    if title:
                        break
            if title:
                votes.setdefault((start, title), Counter())[cid] += 1
    return names, votes


def read_cache():
    index_path = os.path.join(EPG_DIR, 'index.json')
    try:
        with open(index_path, encoding='utf-8') as fp:
            data = json.load(fp)
    except (OSError, ValueError):
        return None, {}
    filename = data.get('file_name', '')
    if not re.fullmatch(r'epg-[a-f0-9]{32}\.xml', filename):
        return data, {}
    path = os.path.join(EPG_DIR, filename)
    if not os.path.isfile(path):
        return data, {}
    names = {}
    programmes = {}
    for element in entries(path):
        tag = element.tag.rsplit('}', 1)[-1]
        if tag == 'channel':
            cid = element.get('id') or ''
            if not cid:
                continue
            collected = []
            for child in element:
                if child.tag.rsplit('}', 1)[-1] != 'display-name':
                    continue
                text = ' '.join(''.join(child.itertext()).split())
                if text:
                    collected.append(text)
            names[cid] = collected
        elif tag == 'programme':
            cid = element.get('channel') or ''
            start = parse_start(element.get('start'))
            stop = parse_start(element.get('stop'))
            if not cid or start is None or stop is None or stop <= start:
                continue
            title = ''
            lang = ''
            for child in element:
                if child.tag.rsplit('}', 1)[-1] == 'title':
                    text = ' '.join(''.join(child.itertext()).split())
                    if text and (not title or (child.get('lang') or '').lower() in ('ko', 'kor', 'kr')):
                        title = text
                        lang = (child.get('lang') or '').lower()
            if title:
                programmes.setdefault(cid, []).append((start, stop, title))
    return data, {'path': path, 'names': names, 'programmes': programmes}


def current_slot(slots, timestamp):
    active = [slot for slot in slots if slot[0] <= timestamp < slot[1]]
    if active:
        return max(active, key=lambda slot: slot[0])
    upcoming = [slot for slot in slots if slot[0] > timestamp]
    if upcoming:
        return min(upcoming, key=lambda slot: slot[0])
    return None


def read_settings():
    found = {}
    try:
        connection = sqlite3.connect(f'file:{DB_PATH}?mode=ro', uri=True)
    except sqlite3.Error:
        return found
    try:
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            if 'setting' not in table:
                continue
            try:
                rows = connection.execute(f'SELECT key, value FROM "{table}"').fetchall()
            except sqlite3.Error:
                continue
            for key, value in rows:
                if 'epg' in key and value:
                    found[f'{table}.{key}'] = value
    finally:
        connection.close()
    return found


def read_channels():
    """채널 표를 읽는다. 예전 DB에 없는 열이 있어도 최대한 읽는다."""
    table = 'hdhomerun_ff_channel'
    try:
        connection = sqlite3.connect(f'file:{DB_PATH}?mode=ro', uri=True)
        connection.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        print(f'[안내] DB를 열지 못했습니다: {exc}')
        return []
    try:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if table not in tables:
            print(f'[안내] {DB_PATH} 에 {table} 표가 없습니다. 표 목록: {sorted(tables)}')
            return []
        columns = [row[1] for row in connection.execute(f'PRAGMA table_info({table})')]
        wanted = ['channel_id', 'guide_number', 'name', 'broadcast_name', 'epg_channel_id',
                  'epg_channel_name', 'name_override', 'enabled', 'device_id']
        selected = [column for column in wanted if column in columns]
        rows = connection.execute(
            f"SELECT {', '.join(selected)} FROM {table} ORDER BY channel_id").fetchall()
        result = []
        for row in rows:
            item = dict(row)
            # 화면 표시 이름은 name_override > epg_channel_name > 수신 이름 순서다.
            item['display_name'] = (item.get('name_override') or item.get('epg_channel_name')
                                    or item.get('name') or '')
            result.append(item)
        return result
    except sqlite3.Error as exc:
        print(f'[안내] 채널 표를 읽지 못했습니다: {exc}')
        return []
    finally:
        connection.close()


def main():
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

    print(f'hdhomerun_ff 채널 DB : {DB_PATH}')
    print(f'hdhomerun_ff EPG 캐시: {EPG_DIR}')
    settings = read_settings()
    for key, value in settings.items():
        print(f'설정 {key} = {value}')
    url = next((v for k, v in settings.items() if k.endswith('.basic_epg_url')), '')

    cache_index, cache = read_cache()
    if not cache_index:
        print('\n[안내] EPG 캐시가 없습니다. hdhomerun_ff 설정에서 [EPG 불러오기]를 먼저 누르세요.')
    else:
        path = cache.get('path', '')
        stamp = ''
        if path:
            stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(path)))
        print(f"\nEPG 캐시 파일   : {os.path.basename(path) or '-'} ({stamp})")
        print(f"EPG 캐시 갱신   : {cache_index.get('updated_time', '-')}")
        print(f"EPG 캐시 채널 수: {len(cache.get('channels') or cache.get('names') or {})}")
        if url:
            digest = hashlib.sha256(url.encode('utf-8')).hexdigest()
            same = digest == cache_index.get('source_fingerprint')
            print(f'EPG 주소 일치   : {"예" if same else "아니오 (주소가 바뀐 뒤 다시 불러오지 않음)"}')
        if path and os.path.isfile(PLUGIN_OUTPUT):
            newer = os.path.getmtime(PLUGIN_OUTPUT) - os.path.getmtime(path)
            if newer > 60:
                print(f'[경고] EPG 플러그인 결과가 캐시보다 {int(newer // 60)}분 최신입니다.'
                      ' → hdhomerun_ff 에서 [EPG 불러오기]를 눌러야 화면에 반영됩니다.')

    channels = read_channels()
    if not channels:
        print('\n[안내] hdhomerun_ff 채널이 없습니다.')
        return 0
    show_all = '--all' in sys.argv[1:]
    if not show_all:
        usable = [c for c in channels if str(c.get('enabled', 1)) not in ('0', 'False', 'false')]
        if usable:
            print(f'\n[안내] 사용 중인 채널 {len(usable)}개만 표시합니다.'
                  f' (미사용 {len(channels) - len(usable)}개는 --all 로 확인)')
            channels = usable

    source_names, votes = read_source(SOURCE_PATH)
    print(f'\n원본 채널 {len(source_names)}개 / 지문 {len(votes)}건 ({SOURCE_PATH})')

    now = time.time()
    rows = []
    for channel in channels:
        epg_id = channel.get('epg_channel_id') or ''
        slot = None
        if epg_id and cache.get('programmes'):
            slot = current_slot(cache['programmes'].get(epg_id, []), now)
        if not epg_id:
            verdict, detail, source_name = 'EPG 미연결', '', ''
        elif slot is None:
            verdict, detail, source_name = '편성 없음', '', ''
        else:
            start, stop, title = slot
            counts = votes.get((time.strftime('%Y%m%d%H%M%S', time.localtime(start)), title), Counter())
            channel_keys = {norm(value) for value in (channel.get('name'), channel.get('display_name'),
                                                      channel.get('epg_channel_name'))
                            if norm(value)}
            matched = [sid for sid in counts if channel_keys & {norm(n) for n in source_names.get(sid, [])}]
            if matched:
                verdict = '일치'
            elif counts:
                # 표기만 다른 같은 채널인지 확인한다 (예: tvN스토리 / tvN STORY).
                names = [name for sid in counts for name in source_names.get(sid, [])]
                if any(similar(key, norm(name)) for key in channel_keys for name in names):
                    verdict = '이름차이'
                else:
                    verdict = '이름다름'
            else:
                verdict = '지문없음'
            source_name = ''
            top = counts.most_common(1)
            if top:
                source_name = ', '.join(source_names.get(top[0][0], []) or [top[0][0]])
            detail = f'{fmt_time(start)}~{fmt_time(stop)[6:]} {title}'
        rows.append({'channel': channel, 'verdict': verdict, 'detail': detail, 'source': source_name})

    summary = Counter(row['verdict'] for row in rows)

    def number_key(row):
        try:
            return (0, float(row['channel'].get('guide_number') or 0), '')
        except (TypeError, ValueError):
            return (1, 0.0, str(row['channel'].get('guide_number') or ''))

    rows.sort(key=number_key)
    print()
    print('=' * 108)
    print('채널별 "지금 방송" 출처 확인')
    print('=' * 108)
    print(f'{"번호":<7}{"채널명":<18}{"EPG id":<12}{"판정":<9}{"원본 출처 채널":<20}지금 방송')
    for row in rows:
        channel = row['channel']
        print(f'{channel.get("guide_number") or "-":<7}'
              f'{(channel.get("display_name") or "")[:16]:<18}'
              f'{(channel.get("epg_channel_id") or "-")[:10]:<12}'
              f'{row["verdict"]:<9}'
              f'{row["source"][:18]:<20}'
              f'{row["detail"]}')

    print()
    order = ['일치', '이름차이', '이름다름', '지문없음', '편성 없음', 'EPG 미연결']
    parts = [f'{key} {summary[key]}개' for key in order if summary.get(key)]
    print('요약: ' + ' · '.join(parts))

    wrong = [row for row in rows if row['verdict'] in ('이름다름', '지문없음')]
    if wrong:
        print()
        print(f'[확인 필요] {len(wrong)}개 채널의 편성이 다른 채널 것으로 보입니다.')
        for row in wrong:
            channel = row['channel']
            print(f'  {channel.get("guide_number") or "-":<7}{channel.get("display_name")}'
                  f' -> 원본 {row["source"] or "(출처 불명)"} / {row["detail"]}')
    else:
        print()
        print('[정상] 다른 채널 편성이 섞인 곳은 없습니다.')
    return len(wrong)


if __name__ == '__main__':
    sys.exit(0 if main() == 0 else 0)
