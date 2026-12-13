#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EPG 결과 XML의 채널 <-> 편성표 연결을 진단합니다.

결과 파일의 programme 은 원본(MyEPG XMLTV)의 programme 을 그대로 복사한 뒤
channel 속성만 결과 채널 id 로 바꾼 것입니다. 그래서 (start, title) 지문을
이용하면, 결과 채널이 실제로 어느 원본 채널의 편성표를 받았는지 되짚을 수
있습니다. 원본 채널 이름과 결과 채널 이름이 다르면 잘못 붙은 것입니다.

사용법 (FF 컨테이너 안에서):
    python3 /data/plugins/epg/tools/diag_epg.py
    python3 /data/plugins/epg/tools/diag_epg.py --xml /data/xmltv/xmltv_hdhomerun.xml

--xml 을 생략하면 /data/xmltv 의 xmltv_hdhomerun.xml, xmltv_alive.xml,
xmltv_alive_all.xml 을 모두 진단합니다.
"""

import argparse
import os
import re
import sys
import time
import unicodedata
from collections import Counter, defaultdict

DEFAULT_XMLS = [
    '/data/xmltv/xmltv_hdhomerun.xml',
    '/data/xmltv/xmltv_alive.xml',
    '/data/xmltv/xmltv_alive_all.xml',
]
DEFAULT_SOURCES = [
    '/data/plugins/myepg/file/xmltv.xml',
    '/data/plugins/myepg_t/file/xmltv.xml',
    '/data/xmltv/xmltv.xml',
]


def local_name(tag):
    return tag.rsplit('}', 1)[-1] if isinstance(tag, str) else ''


def child_texts(element, name, limit=8):
    values = []
    for child in element:
        if local_name(child.tag) == name and child.text and child.text.strip():
            values.append(child.text.strip())
            if len(values) >= limit:
                break
    return values


def first_text(element, name):
    for child in element:
        if local_name(child.tag) == name and child.text:
            return child.text.strip()
    return ''


def _lxml_root(ET, path):
    """lxml 로 root 를 얻는다. 실패하면 앞부분/인코딩을 보정해 재시도."""
    parser = ET.XMLParser(recover=True, huge_tree=True)
    try:
        return ET.parse(path, parser=parser).getroot()
    except Exception as exc:
        print(f'  [안내] 기본 파싱 실패: {type(exc).__name__}: {exc}')

    # 1) BOM/앞쪽 잡문자(로그 등) 건너뛰고 파일 스트림으로 파싱
    try:
        with open(path, 'rb') as fp:
            head = fp.read(65536)
            position = head.find(b'<')
            fp.seek(position if position > 0 else 0)
            parser = ET.XMLParser(recover=True, huge_tree=True)
            return ET.parse(fp, parser=parser).getroot()
    except Exception as exc:
        print(f'  [안내] 앞부분 보정 후 파싱 실패: {type(exc).__name__}: {exc}')

    # 2) XML 선언의 인코딩이 실제 바이트와 다를 때: UTF-8 로 재해석
    try:
        size = os.path.getsize(path)
        if size > 400 * 1024 * 1024:
            print('  [안내] 파일이 너무 커서 인코딩 보정을 건너뜁니다.')
            return None
        with open(path, 'rb') as fp:
            raw = fp.read()
        text = raw.decode('utf-8', 'replace')
        text = re.sub(r'^\s*<\?xml[^>]*\?>', '<?xml version="1.0" encoding="UTF-8"?>', text, count=1)
        parser = ET.XMLParser(recover=True, huge_tree=True)
        return ET.fromstring(text.encode('utf-8'), parser=parser)
    except Exception as exc:
        print(f'  [안내] 인코딩 보정 후 파싱 실패: {type(exc).__name__}: {exc}')
    return None


def _collect_from_root(root):
    channels = {}
    programmes = defaultdict(list)
    orphan = 0
    for element in root:
        tag = local_name(element.tag)
        if tag == 'channel':
            cid = (element.get('id') or '').strip()
            if cid:
                channels.setdefault(cid, child_texts(element, 'display-name') or [cid])
        elif tag == 'programme':
            cid = (element.get('channel') or '').strip()
            if not cid:
                orphan += 1
                continue
            programmes[cid].append((
                (element.get('start') or '').strip(),
                (element.get('stop') or '').strip(),
                first_text(element, 'title'),
            ))
    return channels, programmes, orphan


def _collect_etree(path):
    """lxml 이 없을 때의 표준 라이브러리 경로 (인코딩/앞부분 보정 포함)."""
    import xml.etree.ElementTree as ET2
    errors = []
    for encoding in ('utf-8', None):
        channels = {}
        programmes = defaultdict(list)
        orphan = 0
        try:
            with open(path, 'rb') as fp:
                head = fp.read(65536)
                position = head.find(b'<')
                fp.seek(position if position > 0 else 0)
                parser = ET2.XMLParser(encoding=encoding) if encoding else None
                stack = []
                for event, element in ET2.iterparse(fp, events=('start', 'end'), parser=parser):
                    if event == 'start':
                        stack.append(element)
                        continue
                    if stack:
                        stack.pop()
                    tag = local_name(element.tag)
                    if tag == 'channel' and stack:
                        cid = (element.get('id') or '').strip()
                        if cid:
                            channels.setdefault(cid, child_texts(element, 'display-name') or [cid])
                    elif tag == 'programme' and stack:
                        cid = (element.get('channel') or '').strip()
                        if not cid:
                            orphan += 1
                        else:
                            programmes[cid].append((
                                (element.get('start') or '').strip(),
                                (element.get('stop') or '').strip(),
                                first_text(element, 'title'),
                            ))
                    element.clear()
                    try:
                        stack[-1].remove(element)
                    except Exception:
                        pass
            return channels, programmes, orphan
        except Exception as exc:
            errors.append(f'{type(exc).__name__}: {exc}')
    raise RuntimeError(' / '.join(errors) or 'parse failed')


def read_channels(path):
    """(channels: id->[names], programmes: id->[(start, stop, title)], orphan)."""
    try:
        from lxml import etree as ET
    except ImportError:
        ET = None
    if ET is not None:
        root = _lxml_root(ET, path)
        if root is not None:
            return _collect_from_root(root)
    return _collect_etree(path)


def norm(value):
    text = unicodedata.normalize('NFKC', str(value or '')).strip().lower()
    text = re.sub(r'[\s\-_./()\[\]{}]+', '', text)
    for suffix in ('fhd', 'uhd', 'hd'):
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[:-len(suffix)]
    return text


def build_vote_index(programmes):
    index = defaultdict(Counter)
    for cid, items in programmes.items():
        for start, _stop, title in items:
            index[(start[:14], title.strip())][cid] += 1
    return index


def file_note(path):
    try:
        stat = os.stat(path)
        return (f'{stat.st_size / 1024 / 1024:.1f} MB, '
                f'수정 {time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))}')
    except Exception:
        return ''


def diagnose(xml_path, source_channels, vote_index, show, save_file=True):
    channels, programmes, orphan = read_channels(xml_path)
    rows = []
    empty = []

    for cid, names in channels.items():
        items = programmes.get(cid, [])
        if not items:
            empty.append((cid, names))
            continue
        votes = Counter()
        for start, _stop, title in items:
            votes.update(vote_index.get((start[:14], title.strip()), {}))

        ranking = votes.most_common(3)
        top_id = ranking[0][0] if ranking else ''
        top_count = ranking[0][1] if ranking else 0
        source_names = source_channels.get(top_id, [])

        reasons = []
        result_keys = {norm(name) for name in names if norm(name)}
        source_keys = {norm(name) for name in source_names if norm(name)}
        if result_keys and source_keys and not (result_keys & source_keys):
            reasons.append('이름불일치')
        if len(ranking) > 1 and ranking[0][1] == ranking[1][1]:
            reasons.append('출처불명')
        if top_count < len(items) * 0.8:
            reasons.append('일부만일치')

        rows.append({
            'cid': cid,
            'names': names,
            'count': len(items),
            'top_id': top_id,
            'top_count': top_count,
            'source_names': source_names,
            'reasons': reasons,
        })

    suspicious = [row for row in rows if row['reasons']]
    exact = [row for row in rows if not row['reasons']]
    lines = []

    def emit(text=''):
        lines.append(text)
        print(text)

    emit()
    emit('=' * 100)
    emit(f'[{os.path.basename(xml_path)}]  {file_note(xml_path)}')
    emit(f'채널 {len(channels)}개 / 편성 {sum(len(v) for v in programmes.values())}건'
         + (f' / channel 속성 없는 편성 {orphan}건' if orphan else ''))
    emit('=' * 100)
    emit(f'편성표가 붙은 채널 {len(rows)}개 / 편성표가 없는 채널 {len(empty)}개')
    emit(f'  정상 {len(exact)}개 · 의심 {len(suspicious)}개')

    if suspicious:
        emit()
        emit('의심 채널 (결과 채널  ->  실제 편성표 출처)')
        emit(f'{"결과id":<12}{"결과 채널명":<20}{"편성":>5}  {"원본id":<14}{"원본 채널명":<20}{"일치":>5}  사유')
        for row in sorted(suspicious, key=lambda r: (-len(r['reasons']), -r['top_count']))[:show]:
            emit(f'{row["cid"][:11]:<12}{(row["names"][0] if row["names"] else "")[:19]:<20}'
                 f'{row["count"]:>5}  {row["top_id"][:13]:<14}'
                 f'{(row["source_names"][0] if row["source_names"] else "-")[:19]:<20}'
                 f'{row["top_count"]:>5}  {",".join(row["reasons"])}')

    if empty:
        emit()
        emit('편성표가 없는 채널 (매칭 실패)')
        for cid, names in empty[:show]:
            emit(f'{cid[:11]:<12}{" / ".join(names)[:70]}')

    if exact:
        emit()
        emit('정상 채널 샘플 (앞 10개)')
        for row in exact[:10]:
            emit(f'{row["cid"][:11]:<12}{(row["names"][0] if row["names"] else "")[:22]:<24}-> '
                 f'{row["top_id"][:11]:<12}{(row["source_names"][0] if row["source_names"] else "-")[:22]:<24}'
                 f'({row["count"]}건)')

    if save_file:
        report_path = xml_path + '.diag.txt'
        try:
            with open(report_path, 'w', encoding='utf-8') as fp:
                fp.write('\n'.join(lines) + '\n')
            emit()
            emit(f'리포트 저장: {report_path}')
        except Exception as exc:
            emit(f'리포트 저장 실패: {exc}')

    return len(suspicious), len(empty)


def main():
    parser = argparse.ArgumentParser(description='EPG 결과 XML 채널 연결 진단')
    parser.add_argument('--xml', action='append', default=None,
                        help='진단할 결과 XML (여러 번 지정 가능)')
    parser.add_argument('--source', default=None,
                        help='원본 MyEPG XMLTV 경로')
    parser.add_argument('--show', type=int, default=200, help='출력할 채널 줄 수 (기본 200)')
    parser.add_argument('--no-file', action='store_true', help='리포트 파일을 만들지 않음')
    args = parser.parse_args()

    xml_paths = [p for p in (args.xml or []) if os.path.exists(p)]
    if not xml_paths:
        xml_paths = [p for p in DEFAULT_XMLS if os.path.exists(p)]
    if not xml_paths:
        print('결과 XML을 찾지 못했습니다. --xml 로 지정해 주세요.')
        return 2

    source_path = args.source or next((p for p in DEFAULT_SOURCES if os.path.exists(p)), '')
    if not source_path or not os.path.exists(source_path):
        print('원본 XMLTV를 찾지 못했습니다. --source 로 지정해 주세요.')
        return 2

    try:
        import lxml  # noqa: F401
        parser_name = 'lxml'
    except ImportError:
        parser_name = '표준 xml (lxml 없음)'
    print(f'파서: {parser_name}')
    print(f'원본: {source_path} ({file_note(source_path)})')

    try:
        source_channels, source_programmes, _ = read_channels(source_path)
    except Exception as exc:
        print(f'원본 XMLTV를 읽지 못했습니다: {type(exc).__name__}: {exc}')
        print('myepg 가 아직 파일을 쓰는 중일 수 있습니다. 잠시 후 다시 실행해 보세요.')
        return 3
    if not source_channels:
        print('원본 XMLTV에서 channel 을 찾지 못했습니다. 파일 내용을 확인해 주세요.')
        return 3

    print(f'원본 채널 {len(source_channels)}개 / 편성 {sum(len(v) for v in source_programmes.values())}건')
    vote_index = build_vote_index(source_programmes)

    total_suspicious = total_empty = 0
    for xml_path in xml_paths:
        suspicious, empty = diagnose(xml_path, source_channels, vote_index,
                                     args.show, save_file=not args.no_file)
        total_suspicious += suspicious
        total_empty += empty

    print()
    print(f'전체 요약: 의심 {total_suspicious}개 / 매칭실패 {total_empty}개')
    return 0


if __name__ == '__main__':
    sys.exit(main())
