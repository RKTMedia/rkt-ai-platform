"""Qt-only desktop entry point (existing shortcuts remain valid)."""
import os,sys
def main():
    try:
        from .qt_workspace import main as launch
    except ImportError as e:
        msg='Не удалось загрузить Qt. Установите зависимости из requirements-qt.txt: '+str(e)
        if os.name=='nt':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,msg,'RKT AI',0x10)
        else:print(msg,file=sys.stderr)
        return 1
    return launch()
if __name__=='__main__':raise SystemExit(main())
