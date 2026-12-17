# -*- mode: python ; coding: utf-8 -*-

block_cipher = None

import os
import re
import subprocess
import sys

from PyInstaller.utils.hooks import copy_metadata, collect_data_files, collect_dynamic_libs

codesign_identity = os.environ.get('STYLEAI_MACOS_CODESIGN_IDENTITY') or None
if '--local-sign' in sys.argv[1:]:
    try:
        keychain = subprocess.run(
            ['/usr/bin/security', 'find-identity', '-v', '-p', 'codesigning'],
            capture_output=True, text=True, check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        raise SystemExit('Could not read code-signing identities from macOS Keychain.') from None
    identities = re.findall(
        r'^\s*\d+\)\s+([0-9A-Fa-f]{40})\s+"Apple Development:[^"\r\n]+"[ \t]*$',
        keychain.stdout, re.MULTILINE,
    )
    if not identities:
        raise SystemExit('No valid Apple Development signing identity found in macOS Keychain. Create one in Xcode and retry.')
    if codesign_identity:
        if codesign_identity.upper() not in {identity.upper() for identity in identities}:
            raise SystemExit('The configured signing fingerprint does not match a valid Apple Development identity. Check git config --local styleai.developmentIdentity.')
        codesign_identity = codesign_identity.upper()
    elif len(identities) == 1:
        codesign_identity = identities[0]
    else:
        raise SystemExit('Multiple valid Apple Development signing identities found. Run security find-identity -v -p codesigning, then git config --local styleai.developmentIdentity FINGERPRINT.')

# Collect package data and metadata needed by the frozen runtime.
datas = collect_data_files('open_clip')
datas += copy_metadata('llama-cpp-python')
datas += [('server/llama.cpp-LICENSE.txt', 'licenses')]
llama_binaries = collect_dynamic_libs('llama_cpp')
if not llama_binaries:
    raise SystemExit('Missing bundled llama.cpp libraries')
datas += [('server/src/migrations/versions/*.py', 'migrations/versions')]
datas += copy_metadata('tqdm')
datas += copy_metadata('transformers')
datas += copy_metadata('tokenizers')
datas += copy_metadata('huggingface-hub')
datas += copy_metadata('filelock')
datas += copy_metadata('numpy')
datas += copy_metadata('packaging')
datas += copy_metadata('regex')
datas += copy_metadata('requests')
datas += copy_metadata('safetensors')
datas += copy_metadata('pyyaml')
datas += copy_metadata('certifi')
datas += copy_metadata('charset-normalizer')
datas += copy_metadata('idna')
datas += copy_metadata('urllib3')
datas += copy_metadata('scipy')
datas += copy_metadata('scikit-learn')
# datas += collect_data_files('Pillow')

a = Analysis(
    ['server/src/styleai_server.py'],
    pathex=['server/src'],
    binaries=llama_binaries,
    datas=datas,
    hiddenimports=['chromadb.telemetry.product.posthog', 'chromadb', 'chromadb.api.rust', 'torch', 'torchvision', 'PIL._imaging', 'scipy', 'scipy.special', 'sklearn', 'sklearn.utils._param_validation'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'IPython', 'jupyter', 'notebook', 'pandas'],
    win_no_prefer_redirects=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='styleai-server',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=codesign_identity,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='styleai-server',
)
