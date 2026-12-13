"""User-requested local file chooser; a separate GUI process keeps the web server responsive."""
import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path


def choose_windows_file():
    """Use the Windows common dialog directly, without a second UI runtime."""
    class OPENFILENAMEW(ctypes.Structure):
        _fields_=[('lStructSize',wintypes.DWORD),('hwndOwner',wintypes.HWND),
            ('hInstance',wintypes.HINSTANCE),('lpstrFilter',wintypes.LPCWSTR),
            ('lpstrCustomFilter',wintypes.LPWSTR),('nMaxCustFilter',wintypes.DWORD),
            ('nFilterIndex',wintypes.DWORD),('lpstrFile',wintypes.LPWSTR),
            ('nMaxFile',wintypes.DWORD),('lpstrFileTitle',wintypes.LPWSTR),
            ('nMaxFileTitle',wintypes.DWORD),('lpstrInitialDir',wintypes.LPCWSTR),
            ('lpstrTitle',wintypes.LPCWSTR),('Flags',wintypes.DWORD),
            ('nFileOffset',wintypes.WORD),('nFileExtension',wintypes.WORD),
            ('lpstrDefExt',wintypes.LPCWSTR),('lCustData',ctypes.c_ssize_t),
            ('lpfnHook',ctypes.c_void_p),('lpTemplateName',wintypes.LPCWSTR),
            ('pvReserved',ctypes.c_void_p),('dwReserved',wintypes.DWORD),('FlagsEx',wintypes.DWORD)]
    buffer=ctypes.create_unicode_buffer(32768)
    request=OPENFILENAMEW()
    request.lStructSize=ctypes.sizeof(request)
    request.lpstrFilter='CAD 图纸\0*.dwg;*.dxf\0DWG 图纸\0*.dwg\0DXF 图纸\0*.dxf\0\0'
    request.nFilterIndex=1
    request.lpstrFile=ctypes.cast(buffer,wintypes.LPWSTR)
    request.nMaxFile=len(buffer)
    request.lpstrTitle='物流规划 · 选择 DWG 或 DXF 图纸'
    request.Flags=0x00080000|0x00001000|0x00000800|0x00000008  # Explorer, existing file/path, keep cwd
    comdlg=ctypes.WinDLL('comdlg32',use_last_error=True)
    comdlg.GetOpenFileNameW.argtypes=[ctypes.POINTER(OPENFILENAMEW)]
    comdlg.GetOpenFileNameW.restype=wintypes.BOOL
    print('正在打开 Windows 图纸文件窗口',flush=True)
    if comdlg.GetOpenFileNameW(ctypes.byref(request)):
        return buffer.value
    code=comdlg.CommDlgExtendedError()
    if code:
        raise OSError('Windows 文件窗口错误 '+hex(code))
    return ''


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    try:
        path=choose_windows_file()
        result=dict(status='selected' if path else 'cancelled',path=path or None)
    except Exception as error:
        result=dict(status='unavailable',message='无法打开本机文件窗口：'+str(error))
    args.output.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
    print(json.dumps(dict(status=result['status']),ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
