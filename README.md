# EPG (taedolbox)

MyEPG가 만든 `xmltv.xml`을 읽어서 아래 결과 파일의 **편성표(programme)** 를 다시 채웁니다.

- `/data/xmltv/xmltv_hdhomerun.xml`
- `/data/xmltv/xmltv_alive.xml`
- `/data/xmltv/xmltv_alive_all.xml`

채널 목록/순서/아이콘은 기존 결과 파일(`.tpl`)을 그대로 사용합니다.

## 동작 방식

1. MyEPG XMLTV 원본 확인 (`/data/plugins/myepg/file/xmltv.xml`, 없으면 자동 탐색)
2. 원본이 이전과 같으면 SKIP
3. 채널 이름/별칭으로 매칭
4. 매칭 비율이 기준(기본 50%) 미만이면 실패 → **기존 결과 파일 유지**
5. 성공 시에만 실제 파일 교체 (직전 파일은 `.last_good`로 백업)

## 자동 갱신

- 이 플러그인은 **자체 스케줄러**를 사용합니다. (기본 `0 4 * * *`)
- `myepg` 플러그인도 자체 스케줄러를 사용합니다. (기본 `0 3 * * *`)
- 두 스케줄러가 각각 등록되어 있어야 하며, EPG 쪽을 myepg 이후 시간으로 두면 됩니다.

## API (기존 주소 유지)

- `/epg/api/xml/hdhomerun`
- `/epg/api/xml/alive`
- `/epg/api/xml/alive_all`

HDHomeRun/Alive 플러그인은 수정할 필요가 없습니다.

## 설치

FlaskFarm 플러그인 설치에서 아래 주소를 사용합니다.

```
https://github.com/taedolbox/epg
```

설치 폴더는 `/data/plugins/epg` 이며, 기존 `epg`와 같은 주소/DB 이름을 사용합니다.
