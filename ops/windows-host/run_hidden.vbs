' run_hidden.vbs — 用隱藏視窗執行指令，避免排程工作在桌面閃出黑框
' 用法： wscript.exe "run_hidden.vbs" "<exe>" "<arg1>" "<arg2>" ...
' 會等待子行程結束並回傳其 exit code，讓工作排程器仍看得到成功/失敗。
Option Explicit
Dim sh, i, cmd, rc
Set sh = CreateObject("WScript.Shell")

If WScript.Arguments.Count = 0 Then
  WScript.Quit 2
End If

cmd = ""
For i = 0 To WScript.Arguments.Count - 1
  cmd = cmd & """" & WScript.Arguments(i) & """"
  If i < WScript.Arguments.Count - 1 Then cmd = cmd & " "
Next

' 0 = 隱藏視窗； True = 等待結束並取回 exit code
rc = sh.Run(cmd, 0, True)
WScript.Quit rc
