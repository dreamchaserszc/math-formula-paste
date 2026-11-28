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

extraArgs = ""
isSilent = False
If WScript.Arguments.Count > 0 Then
    For i = 0 To WScript.Arguments.Count - 1
        arg = WScript.Arguments(i)
        If arg = "--silent" Then
            extraArgs = extraArgs & " --silent"
            isSilent = True
        ElseIf arg = "--restart" Then
            extraArgs = extraArgs & " --restart"
        End If
    Next
End If

sh.CurrentDirectory = workDir
If Not isSilent Then
    rcCheck = sh.Run("""" & pywExe & """ -m formula_paste.tray_app --selfcheck", 0, True)
    If rcCheck <> 0 Then
        MsgBox ChrW(21551) & ChrW(21160) & ChrW(-32278) & ChrW(26816) & ChrW(26410) & ChrW(-28646) & ChrW(-28729) & ChrW(-244) & ChrW(-29705) & ChrW(21452) & ChrW(20987) & ChrW(12300) & ChrW(29615) & ChrW(22659) & ChrW(-32278) & ChrW(26816) & ChrW(19982) & ChrW(25490) & ChrW(-27367) & ".bat" & ChrW(12301) & ChrW(26597) & ChrW(30475) & ChrW(20855) & ChrW(20307) & ChrW(21407) & ChrW(22240) & ChrW(12290), 16, ChrW(25968) & ChrW(23398) & ChrW(20844) & ChrW(24335) & ChrW(31186) & ChrW(-29388) & " (QuickMathPaste)"
        WScript.Quit rcCheck
    End If
End If
sh.Run """" & pywExe & """ -m formula_paste.tray_app" & extraArgs, 0, False
