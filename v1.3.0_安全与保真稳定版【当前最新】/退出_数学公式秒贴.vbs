Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")
verDir  = fso.GetParentFolderName(WScript.ScriptFullName)
workDir = verDir & "\03_" & ChrW(26680) & ChrW(24515) & ChrW(31243) & ChrW(24207) & ChrW(28304) & ChrW(30721)
pywExe  = workDir & "\runtime\pythonw.exe"
If Not fso.FileExists(pywExe) Then
    userHome = sh.ExpandEnvironmentStrings("%USERPROFILE%")
    pywExe = userHome & "\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\pythonw.exe"
End If
If Not fso.FileExists(pywExe) Then
    pywExe = "pythonw.exe"
End If
sh.CurrentDirectory = workDir
rc = sh.Run("""" & pywExe & """ -m formula_paste.tray_app --stop", 0, True)
If rc = 0 Then
    MsgBox ChrW(25968) & ChrW(23398) & ChrW(20844) & ChrW(24335) & ChrW(31186) & ChrW(-29388) & " (QuickMathPaste) " & ChrW(24050) & ChrW(23433) & ChrW(20840) & ChrW(-28672) & ChrW(20986) & ChrW(21518) & ChrW(21488) & ChrW(-28720) & ChrW(-30644) & ChrW(12290), 64, ChrW(25968) & ChrW(23398) & ChrW(20844) & ChrW(24335) & ChrW(31186) & ChrW(-29388) & " (QuickMathPaste)"
ElseIf rc = 1 Then
    MsgBox ChrW(25968) & ChrW(23398) & ChrW(20844) & ChrW(24335) & ChrW(31186) & ChrW(-29388) & " " & ChrW(24403) & ChrW(21069) & ChrW(26410) & ChrW(22312) & ChrW(21518) & ChrW(21488) & ChrW(-28720) & ChrW(-30644) & ChrW(12290), 64, ChrW(25968) & ChrW(23398) & ChrW(20844) & ChrW(24335) & ChrW(31186) & ChrW(-29388) & " (QuickMathPaste)"
Else
    MsgBox ChrW(21518) & ChrW(21488) & ChrW(27491) & ChrW(22312) & ChrW(25191) & ChrW(-30644) & ChrW(25991) & ChrW(26723) & ChrW(-28820) & ChrW(25442) & ChrW(-244) & ChrW(31561) & ChrW(24453) & ChrW(-29307) & ChrW(26102) & ChrW(26242) & ChrW(26410) & ChrW(-28672) & ChrW(20986) & ChrW(-244) & ChrW(-29705) & ChrW(31245) & ChrW(21518) & ChrW(20877) & ChrW(-29739) & ChrW(12290), 48, ChrW(25968) & ChrW(23398) & ChrW(20844) & ChrW(24335) & ChrW(31186) & ChrW(-29388) & " (QuickMathPaste)"
End If
