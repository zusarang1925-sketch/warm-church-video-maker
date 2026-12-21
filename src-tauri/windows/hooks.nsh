; 따뜻한 영상 — 설치 직후 바탕화면 바로가기를 자동으로 만듭니다.
; Tauri 2 NSIS 설정에는 desktopShortcut 옵션이 없어, 공식 installerHooks(NSIS_HOOK_POSTINSTALL)로 처리합니다.
; (Tauri 기본 설치 스크립트가 정의한 CreateOrUpdateDesktopShortcut 함수를 그대로 호출)
!macro NSIS_HOOK_POSTINSTALL
  Call CreateOrUpdateDesktopShortcut
!macroend
