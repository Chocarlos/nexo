!include "LogicLib.nsh"
!include "WinMessages.nsh"

; Keep other user PATH entries when installing or removing Nexo.
!macro NexoUpdatePath MODE
  ReadRegStr $0 HKCU "Environment" "Path"
  StrCpy $1 "$INSTDIR\resources\bin"
  StrCpy $2 ""
  StrCpy $3 ""
  StrCpy $4 0
  StrCpy $6 0
  nexo_loop_${MODE}:
    StrCpy $5 $0 1 $4
    IntOp $4 $4 + 1
    StrCmp $5 ";" nexo_token_${MODE}
    StrCmp $5 "" nexo_last_${MODE}
    StrCpy $3 "$3$5"
    Goto nexo_loop_${MODE}
  nexo_token_${MODE}:
    StrCmp $3 $1 nexo_found_${MODE}
    StrCmp $3 "" nexo_next_${MODE}
    StrCmp $2 "" 0 +3
      StrCpy $2 $3
      Goto nexo_next_${MODE}
    StrCpy $2 "$2;$3"
    Goto nexo_next_${MODE}
  nexo_found_${MODE}:
    StrCpy $6 1
  nexo_next_${MODE}:
    StrCpy $3 ""
    Goto nexo_loop_${MODE}
  nexo_last_${MODE}:
    ; Process the final entry through the same token handling.
    StrCmp $3 $1 0 +3
      StrCpy $6 1
      Goto nexo_finish_${MODE}
    StrCmp $3 "" nexo_finish_${MODE}
    StrCmp $2 "" 0 +3
      StrCpy $2 $3
      Goto nexo_finish_${MODE}
    StrCpy $2 "$2;$3"
  nexo_finish_${MODE}:
  !if "${MODE}" == "add"
    StrCmp $6 1 nexo_done_${MODE}
    StrCmp $2 "" 0 +3
      StrCpy $2 $1
      Goto nexo_write_${MODE}
    StrCpy $2 "$2;$1"
  !else
    StrCmp $6 1 nexo_write_${MODE} nexo_done_${MODE}
  !endif
  nexo_write_${MODE}:
    WriteRegExpandStr HKCU "Environment" "Path" $2
    SendMessage ${HWND_BROADCAST} ${WM_WININICHANGE} 0 "STR:Environment" /TIMEOUT=5000
  nexo_done_${MODE}:
!macroend

!macro customInstall
  !insertmacro NexoUpdatePath add
!macroend

!macro customUnInstall
  ${IfNot} ${isUpdated}
    !insertmacro NexoUpdatePath remove
  ${EndIf}
!macroend
