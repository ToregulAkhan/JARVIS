Set objShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
objShell.CurrentDirectory = fso.GetParentFolderName(WScript.ScriptFullName)
exitCode = objShell.Run("""" & fso.BuildPath(objShell.CurrentDirectory, "start_bot.bat") & """", 0, True)
WScript.Quit exitCode
