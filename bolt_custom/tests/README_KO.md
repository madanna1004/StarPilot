# 우리 변경 사항 테스트

`paddle5-bolt-custom`은 PR로만 바꾸고, GitHub Actions의 `logic`과 `vehicle`이 모두 통과했을 때만 머지한다.

1. 작업마다 새 워크트리와 브랜치를 만든다.
2. 바꾼 동작의 테스트를 추가하거나 고친다. 통과시키려고 테스트를 빼거나 느슨하게 하지 않는다.
3. 콤마에 있는 실제 주행 로그로 바꾸기 전과 후를 재생해 비교하고, 시뮬레이션도 돌린다. 주행 기록은 이 공개 저장소에 올리지 않는다.
4. 포크 안에서 PR을 열고, 두 검사가 통과하면 머지한다.

| 테스트 | 지키는 것 |
|---|---|
| `pure/test_camera_slowdown.py` | 카메라 감속은 속도를 낮추기만 하고, 10초 전에 제한속도에 맞추며(큰 폭 감속도 더 일찍), 감속을 부드럽게 풀고, 안내 뒤 다시 가속하지 않는다 |
| `pure/test_lead_guard.py` | 앞차 감속 보강은 제동만 더하고, 실제로 제동하는 앞차와 이 차에만 작동한다 |
| `pure/test_display_only.py` | 폰의 경로·회전·차로·구간 정보는 화면 표시에만 쓴다 |
| `pure/test_navi_app_data.py` | 폰 앱이 보낸 카메라·차로·안내를 바르게 읽고 잘못된 값은 버린다 |
| `pure/test_navi_link.py` | 연결은 살아 있는데 값이 없는 폰을 다시 연결하게 하고(점점 뜸하게), 지도 프레임을 놓치면 다음 키프레임까지 기다린다 |
| `pure/test_comma_screen.py` | HUD 창을 열고 닫아도 comma 화면의 밝기와 전원이 그대로다. 폰의 직접 무선 연결은 연결할 때마다 거절하고, 끊긴 연결은 매번 기록한다 |
| `pure/test_hud_brightness.py` | HUD와 comma 화면의 자동 밝기가 comma 3 카메라에 맞게 낮에는 100 %, 밤에도 80 % 아래로 내려가지 않는다. comma 4 값은 그대로다 |
| `vehicle/test_planner.py` | 출발·회전 가속 제한, 실제 플래너의 카메라 감속 |
| `vehicle/test_lead_sim.py` | 회생제동만 있는 이 차가 앞차 뒤에 정차한다 (평지·내리막) |
| `vehicle/test_stop_gap.py` | 서 있는 앞차 뒤에 약 5 m로 다가가 선다. 제동을 줄이기만 하고 가속하지 않으며, 앞차가 확실하지 않거나 사이에 사람이 있으면 다가가지 않는다 |
| `vehicle/test_ramp_slowdown.py` | 방향지시등을 켠 램프에서도 커브 전에 감속하고, 차로 변경에서는 감속하지 않는다 |
| `vehicle/test_plain_camera.py` | "카메라 색 유지"를 켜면 주행 화면의 카메라 영상이 원본 그대로 나온다(색 보정과 위쪽의 어두운 막 없음). 끄면 예전과 같다 |
| `vehicle/test_bolt_car.py` | 페달, 크루즈 취소 버튼, 기어, 저속 조향 |
| `vehicle/test_cem_creep_hold.py` | 빨간불에 선 뒤 가속 페달 없이 조금 굴러도 정지 유지를 풀지 않는다 (진짜 녹색불·가속 페달은 그대로) |
| `vehicle/test_highway_stop_margin.py` | 고속도로(시속 90 km/h 이상)의 평소 모델 경로를 빨간불로 보지 않는다 (진짜 신호와 시내 속도는 그대로) |
| `vehicle/test_sign_reader_off.py` | 카메라 표지판 인식(속도·정지 표지판)은 이 차에서 켜지 않고, 빨간불 정지는 그것 없이 그대로 작동한다 (다른 차는 그대로) |
| `vehicle/test_panda_cancel.py` | 안전 펌웨어가 올바른 취소 버튼만 통과시킨다 |
| `vehicle/test_korean.py` | 한글 메뉴 번역 |
| `vehicle/test_hud_sleep.py` | 주차 중 HUD는 comma 화면과 함께 꺼지고 켜진다(주행 중에는 항상 켜짐). 다시 켜져도 지도가 나온다. 사각지대 신호가 오면 도로 경계와 상관없이 차를 최소 2초 표시한다 |
| `vehicle/test_hud_navi_view.py` | HUD가 지도 프레임을 빠짐없이 순서대로 풀고, 주행 중 폰 연결이 끊겨도 주행 화면을 유지하며, 지도 옆에서도 사각지대를 표시한다. 앞차 거리는 1 m 단위다 |
| `vehicle/test_widget_bar.py` | 왼쪽 아래 위젯 막대는 빨간불·앞차·커브·감속처럼 이유가 0.5초 이상 이어질 때만 펼쳐지고, 이유가 끝나면 2초(빨간불은 0.5초) 뒤 접힌다. 테두리 색이나 설정 속도만 바뀌면 열리지 않는다 |
