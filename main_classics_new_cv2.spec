# -*- mode: python ; coding: utf-8 -*-

import os

block_cipher = None


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('./Resources/.', './Resources/.'), ('./README.MD', './')],
    hiddenimports=['cv2'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # 未使用的 Qt 模块。
        # QtNetwork 只在 PySide6/__init__.py 检测到 openssl 目录时才会被导入，
        # 本项目的 PySide6 没有 openssl 目录，因此可以安全移除（约 2.7MB）。
        'PySide6.QtNetwork',
        'PySide6.QtSvg',
        'PySide6.QtQml',
        'PySide6.QtQuick',
        'PySide6.QtQuickWidgets',
        'PySide6.QtPdf',
        'PySide6.QtOpenGL',
        'PySide6.QtOpenGLWidgets',
        'PySide6.QtSql',
        'PySide6.QtTest',
        'PySide6.QtPrintSupport',
        'PySide6.QtPositioning',
        'PySide6.QtWebEngineCore',
        'PySide6.QtWebEngineWidgets',
        # 业务与第三方库都不会在运行时使用的标准库
        'tkinter', 'turtle', 'turtledemo', 'idlelib', 'lib2to3',
        'pydoc', 'pydoc_data',       # 仅被 numpy.info() 局部导入，运行时用不到
        # numpy 的测试/开发子系统（numpy.testing 只在 __getattr__ 里懒加载）
        'numpy.testing', 'numpy.f2py',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# ---------------------------------------------------------------------------
# UPX 配置
# ---------------------------------------------------------------------------
# 注意：upx=True 只有在 PyInstaller 能找到 upx.exe 时才真正生效。
# 之前 DIST 里的文件没有压缩，就是因为 upx 不在 PATH 中。
# 查找顺序：环境变量 UPX_DIR -> 项目下的 tools/upx/。
# 也可以直接在命令行传 --upx-dir，PyInstaller 会自行处理。
_UPX_DIR = None
for _candidate in (
        os.environ.get('UPX_DIR'),
        os.path.join(globals().get('SPECPATH', os.getcwd()), 'tools', 'upx'),
):
    if _candidate and os.path.isfile(os.path.join(_candidate, 'upx.exe')):
        _UPX_DIR = _candidate
        break

if _UPX_DIR:
    # COLLECT 创建时读取这两个配置，因此必须在 COLLECT(...) 之前设置。
    from PyInstaller.config import CONF
    CONF['upx_dir'] = _UPX_DIR
    CONF['upx_available'] = True


# 打包裁剪：移除运行时不需要的文件，减小产物体积。
# 这些资源/库均未被代码引用，删除后不影响现有功能。
_EXCLUDE_KEYWORDS = (
    'opencv_videoio_ffmpeg',              # cv2 视频读写，项目只做图像模板匹配
    'resources/readme',                   # 仅说明文档图片，程序不读取
    'resources/imagetemplate/picmoxi',    # 旧漠西风涛背景图，代码未引用

    # ---- Qt 运行时：保留 QtCore / QtGui / QtWidgets 及必要插件即可 ----
    'qt6qml', 'qt6quick', 'qmltooling',   # 未使用 QML/Quick
    'qt6pdf',
    'qt6opengl', 'opengl32sw',            # 软件 OpenGL 后备，QWidget 不需要
    'qt6network',                         # 未使用网络；qwindows 不依赖它
    'pyside6/qtnetwork.pyd',
    'qt6svg', 'qsvg', 'qsvgicon',         # 未使用 SVG（图标为 .ico/.png）
    'qt6virtualkeyboard', 'qtvirtualkeyboardplugin',
    'plugins/tls',
    'qdirect2d',
    'plugins/platforms/qoffscreen',       # 只保留 qwindows 平台插件
    'plugins/platforms/qminimal',
    'plugins/imageformats/qtiff',         # 只保留 png(内置)/jpeg/ico 等常用格式
    'plugins/imageformats/qwebp',
    'plugins/imageformats/qicns',
    'plugins/imageformats/qpdf',
    'plugins/imageformats/qtga',
    'plugins/imageformats/qwbmp',
    'plugins/styles/qmodernwindowsstyle', # main.py 固定使用 Fusion 样式
    'qtuiotouchplugin',
    'networkinformation', 'qnetworklistmanager',
    'pyside6/translations',               # Qt 翻译文件，界面无多语言
)


def _keep_item(item):
    """按目标路径过滤 PyInstaller 收集的二进制和资源文件。"""
    path = item[0].replace('\\', '/').lower()
    return not any(keyword in path for keyword in _EXCLUDE_KEYWORDS)


# 这一步非常关键：把 PySide6 的冗余剔除，保持精简状态
a.binaries = [item for item in a.binaries if _keep_item(item)]
a.datas = [item for item in a.datas if _keep_item(item)]


cv2_custom_path = os.path.join(
    globals().get('SPECPATH', os.getcwd()),
    '.venv', 'Lib', 'site-packages', 'cv2',
)

# 递归遍历 cv2 文件夹，收集所有文件（包括子文件夹里的 pyd 和 py）
for root, dirs, files in os.walk(cv2_custom_path):
    for file in files:
        src_path = os.path.join(root, file)
        # 计算相对路径，例如 python-3.14/cv2.pyd
        rel_path = os.path.relpath(src_path, cv2_custom_path)
        # 打包后的目标路径：cv2/python-3.14/cv2.pyd
        dest_path = os.path.join('cv2', rel_path).replace('\\', '/')

        # 根据后缀判断：二进制库给 BINARY，普通配置文件给 DATA
        if file.endswith(('.pyd', '.dll', '.so')):
            a.binaries.append((dest_path, src_path, 'BINARY'))
        else:
            a.datas.append((dest_path, src_path, 'DATA'))

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='JiuDancing',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[
        # 大漠/幽灵键鼠的 DLL 已经自带保护或压缩，不要二次处理
        'dm.dll',
        'DmReg.dll',
        'gbild64.dll',
        'gbilmt64.dll',
    ],
    name='JiuDancing',
    icon='./Resources/logo/app_logo.ico',
)
