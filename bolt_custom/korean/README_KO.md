# StarPilot 한국어 번역 작업 정리 (Bolt EV · comma 3)

작업일: 2026-12-08 · 기기: jc01rho/StarPilot paddle5 · 언어 설정 `main_ko`
재부팅 후 화면에서 정상 표시 확인 완료 (사용자 확인).

## 1. 무엇을 했나

| 단계 | 내용 | 항목 수 | GitHub 백업 커밋 | 기기 내 원본 사본 |
|---|---|---|---|---|
| 1 | 기기 메뉴 이름·값·버튼 (번역해도 안전한 것만) | 64 | `964a692` | `/data/backup_before_menu_ko/app_ko.po` |
| 2 | 소리 및 경고 메뉴 | 13 | `10e88e7` | `/data/backup_before_sounds_ko/app_ko.po` |
| 3 | 전체 메뉴 세부설명 (섞임 11 + 미번역 6) | 17 | `1b0d5a7` | `/data/backup_before_desc_ko/app_ko.po` |
| | **합계** | **94** | | |

번역 파일: `openpilot/selfdrive/ui/translations/app_ko.po` (끝부분에 추가만 함, 기존 번역은 수정하지 않음)

## 2. 일부러 영어로 둔 것
- 토크 튜닝 항목 이름 약 30개 (Discord 튜닝 요청·문서와 이름을 맞추기 위해)
- 단위, `ACC Tune`, `Sport+`, `Vehicle Default`, `BluePilot`, `CCM` 같은 고유 이름

## 3. 알아둘 점 (함정)
- **번역은 화면 표시 전용**입니다 (`tr_display`). 설정값·경고 판단은 영어 원문 그대로 저장·처리됩니다.
- **영어·한국어 섞임 원인**: 원래 번역 파일의 틀 `"{} second{}"` → `"{}초{}"`, `"Saved {}"` → `"저장된 {}"` 가 긴 문장의 일부에만 적용되어 "half a초", "저장된 values are…" 처럼 나옴.
  → 해결: 문장 전체를 정확한 msgid로 추가 (정확한 문장이 틀보다 우선 적용됨).
  → 검사할 때 "바뀌었는지"가 아니라 "섞였는지"를 확인해야 함.
- `{}` 가 있는 msgid (예: `"{} s"` → `"{}초"`, `"{}–{} km/h offset"`)는 숫자가 들어간 문구까지 번역함. `{}` 개수가 원문과 같아야 함.
- 변경은 UI가 다시 시작된 뒤(재부팅) 화면에 반영됨.

## 4. 주행 안전 검토 결과 (2026-12-08)
- 번역을 읽는 곳: 화면 UI, galaxy(휴대폰·웹 설정 서버) 두 곳뿐. 조향·가속·제동 프로세스는 번역을 쓰지 않음.
- 번역 파일 5,575개 항목 정상 읽기, `{}` 개수 불일치 0건, 숫자 끼워넣기 오류 0건.
- 사용한 한글 281자 모두 한국어 글꼴(NotoSansCJKkr)에 있음.
- UI가 멈춰도 주행 제어 영향 없음(감시 제외, 자동 재시작).
  galaxy는 감시 대상이라 멈추면 "Process Not Running"으로 부드럽게 해제되지만, 새 번역을 정상으로 읽는 것을 확인함.

## 5. 업데이트 후 다시 넣는 방법 (PR #56 반영 등)
업데이트로 `app_ko.po`가 바뀌면 추가 번역이 사라질 수 있습니다. 주차 상태에서:

```
bash /data/openpilot/bolt_custom/korean/reapply_ko.sh
```

- 이미 번역이 있는 항목은 건너뛰고, 없는 것만 추가합니다.
- 추가 후 94개 전부와 `{}` 문구를 테스트하고, 실패하면 원래 파일로 자동 복구합니다.
- 끝나면 `bash /data/starpilot_backup/backup.sh` 로 백업.
- 업스트림 문구가 바뀐 항목은 추가되지 않을 수 있으니, 결과 줄의 `added / already translated` 수를 확인하세요.

## 6. 되돌리기
원하는 단계 이전 사본을 복사한 뒤 재부팅:

```
cp -p /data/backup_before_menu_ko/app_ko.po /data/openpilot/openpilot/selfdrive/ui/translations/app_ko.po
```
(`menu_ko` = 모든 번역 전, `sounds_ko` = 메뉴만 있는 상태, `desc_ko` = 메뉴+소리 상태)

## 7. 이 폴더의 파일
- `README_KO.md` — 이 문서
- `ko_additions.po` — 추가한 94개 번역 원본 (msgid/msgstr)
- `po_add.py` — 없는 msgid만 추가하고 다시 읽어 검증
- `test_ko_additions.py` — 94개가 그대로 표시되는지, `{}` 문구가 맞는지 테스트
- `reapply_ko.sh` — 주차 확인 → 사본 저장 → 추가 → 테스트 → 실패 시 복구
