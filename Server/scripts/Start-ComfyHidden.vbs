Option Explicit
Dim shell, root, command
Set shell = CreateObject("WScript.Shell")
root = WScript.Arguments(0)
shell.CurrentDirectory = root
command = """" & root & "\python_embeded\python.exe"" -s ComfyUI\main.py --windows-standalone-build --listen 127.0.0.1"
WScript.Quit shell.Run(command, 0, True)
