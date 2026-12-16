# -*- coding: utf-8 -*-
"""홈런 채널 목록으로 EPG 템플릿(.tpl)을 다시 만든다.

EPG 플러그인은 결과 파일을 만들 때 `/data/xmltv/*.tpl` 의 채널 목록·순서를
그대로 복사한다. 그 템플릿은 한 번 만들면 자동으로 갱신되지 않기 때문에,
홈런 플러그인에서 채널을 정리하거나 순서를 바꿔도 EPG 결과에는 반영되지 않는다.
이 도구는 그 템플릿을 현재 채널 목록 기준으로 다시 만든다.

기본은 미리보기(dry-run)이며, `--apply` 를 붙여야 실제로 쓴다.
기존 .tpl 에 있던 채널은 아이콘·이름을 그대로 살리고, 순서만 새로 맞춘다.

사용:
    docker exec -it ff python3 /data/plugins/epg/tools/make_hdhomerun_template.py
    docker exec -it ff python3 /data/plugins/epg/tools/make_hdhomerun_template.py --apply
"""
import glob
import os
import re
import shutil
import sqlite3
import sys
import time

TPL_PATH = os.environ.get('EPG_TPL_PATH', '/data/xmltv/xmltv_hdhomerun.xml.tpl')
DB_GLOB = os.environ.get('HDHOMERUN_DB_GLOB', '/data/db/*hdhomerun*.db')
TABLE = 'hdhomerun_channel'


def find_db():
    """공식 홈런 플러그인의 채널 표를 가진 DB를 찾는다."""
    for path in sorted(glob.glob(DB_GLOB)):
        try:
            connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
            tables = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            connection.close()
        except sqlite3.Error:
            continue
        if TABLE in tables:
            return path
    return ''


def read_channels(path, include_unused):
    connection = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    try:
        columns = {row[1] for row in connection.execute(f'PRAGMA table_info({TABLE})')}
        # 새 hdhomerun(ChannelStore) DB와 구 hdhomerun_ff DB 스키마 모두 지원
        if 'channel_id' in columns:
            wanted = ['channel_id', 'guide_number', 'name', 'epg_channel_name',
                      'name_override', 'group_name', 'manual_group_name', 'selected']
            selected = [column for column in wanted if column in columns]
            order = ('CAST(guide_number AS REAL), guide_number'
                     if 'guide_number' in columns else 'channel_id')
            rows = connection.execute(
                f"SELECT {', '.join(selected)} FROM {TABLE} ORDER BY {order}").fetchall()
            result = []
            for row in rows:
                item = dict(row)
                if not include_unused and 'selected' in item and item.get('selected') == 0:
                    continue
                name = (item.get('epg_channel_name') or item.get('name_override')
                        or item.get('name') or '').strip()
                if not name:
                    continue
                group = (item.get('manual_group_name') or item.get('group_name') or '').strip()
                result.append({'id': str(item.get('channel_id')), 'name': name, 'group': group})
            return result
        wanted = ['id', 'use', 'ch_number', 'for_epg_name', 'scan_name', 'group_name']
        selected = [column for column in wanted if column in columns]
        order = 'ch_number, id' if 'ch_number' in columns else 'id'
        rows = connection.execute(
            f"SELECT {', '.join(selected)} FROM {TABLE} ORDER BY {order}").fetchall()
    finally:
        connection.close()
    result = []
    for row in rows:
        item = dict(row)
        if not include_unused and 'use' in item and not item.get('use'):
            continue
        name = (item.get('for_epg_name') or item.get('scan_name') or '').strip()
        if not name:
            continue
        result.append({'id': str(item.get('id')), 'name': name,
                       'group': (item.get('group_name') or '').strip()})
    return result


def escape(text):
    return (str(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;'))


def read_old_blocks(path):
    """기존 .tpl 의 channel 요소를 id 별로 그대로 보관한다."""
    blocks = {}
    order = []
    if not os.path.isfile(path):
        return blocks, order
    with open(path, encoding='utf-8', errors='replace') as fp:
        text = fp.read()
    for match in re.finditer(r'<channel\b.*?</channel\s*>|<channel\b[^>]*/>', text, re.S):
        block = match.group(0).strip()
        identity = re.search(r'\bid\s*=\s*"([^"]*)"', block)
        if not identity:
            continue
        key = identity.group(1)
        blocks[key] = block
        order.append(key)
    return blocks, order


def main():
    apply_changes = '--apply' in sys.argv[1:]
    include_unused = '--all' in sys.argv[1:]

    db_path = find_db()
    if not db_path:
        print(f'[안내] {DB_GLOB} 에서 {TABLE} 표를 찾지 못했습니다.')
        print('       홈런 플러그인이 설치되어 있는지 확인해 주세요.')
        return 1
    channels = read_channels(db_path, include_unused)
    if not channels:
        print(f'[안내] {db_path} 의 {TABLE} 에 사용 중인 채널이 없습니다.')
        return 1

    blocks, old_order = read_old_blocks(TPL_PATH)
    print(f'홈런 DB   : {db_path}')
    print(f'템플릿    : {TPL_PATH} ({len(old_order)}개 채널)')
    print(f'새 목록   : {len(channels)}개 채널' + ('' if include_unused else ' (사용 중인 채널만)'))

    kept, added, lines = [], [], []
    for channel in channels:
        block = blocks.get(channel['id'])
        if block:
            kept.append(channel)
            lines.append('  ' + block)
        else:
            added.append(channel)
            lines.append(f'  <channel id="{escape(channel["id"])}">'
                         f'<display-name>{escape(channel["name"])}</display-name></channel>')

    new_ids = {channel['id'] for channel in channels}
    removed = [key for key in old_order if key not in new_ids]

    print(f'\n유지 {len(kept)}개 · 추가 {len(added)}개 · 제외 {len(removed)}개')
    for channel in added[:20]:
        print(f'  + {channel["id"]:<6}{channel["name"]} ({channel["group"]})')
    if len(added) > 20:
        print(f'  + ... 외 {len(added) - 20}개')
    for key in removed[:20]:
        name = re.search(r'<display-name[^>]*>(.*?)</display-name>', blocks[key], re.S)
        print(f'  - {key:<6}{name.group(1) if name else ""}')
    if len(removed) > 20:
        print(f'  - ... 외 {len(removed) - 20}개')

    text = '<?xml version="1.0" encoding="UTF-8"?>\n<tv>\n' + '\n'.join(lines) + '\n</tv>\n'
    print('\n--- 새 템플릿 (앞 15줄) ---')
    print('\n'.join(text.splitlines()[:15]))

    if not apply_changes:
        print('\n[미리보기] 실제로 쓰지 않았습니다. 적용하려면 --apply 를 붙여 실행하세요.')
        return 0

    if os.path.isfile(TPL_PATH):
        backup = f'{TPL_PATH}.bak_{time.strftime("%Y%m%d_%H%M%S")}'
        shutil.copy2(TPL_PATH, backup)
        print(f'\n기존 템플릿 백업: {backup}')
    tmp_path = f'{TPL_PATH}.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as fp:
        fp.write(text)
    os.replace(tmp_path, TPL_PATH)
    print(f'템플릿을 새로 썼습니다: {TPL_PATH} ({len(channels)}개 채널)')
    print('다음: epg 플러그인에서 [강제 재생성] -> hdhomerun 화면 새로 고침')
    return 0


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    sys.exit(main())
