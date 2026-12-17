# Install StyleAI for Lightroom Classic

Choose the archive for your computer: `macos-arm64` is for Apple silicon Macs;
`windows-x64` is for 64-bit Intel/AMD Windows. Intel Macs and Windows ARM are
not included in these builds. Lightroom **Classic**, not Lightroom cloud, is
required. The macOS backend needs either Apple notarization or your approval
for that build in macOS. The Windows backend is unsigned.

Use the complete platform ZIP for both installation and upgrades. Lightroom
starts the service from the `styleai-server` folder beside the plug-in.

1. Quit Lightroom Classic. Download the ZIP from the project's GitHub Releases
   page and extract the entire archive to a permanent folder you can write to,
   for example `Documents/StyleAI`. Do not run it from inside the ZIP. A locally
   built ZIP uses the same layout as a GitHub release.
2. Keep `StyleAI.lrplugin` and the `styleai-server` folder together. Do not move
   or rename either one after adding the plug-in. On macOS, Finder may display
   `StyleAI.lrplugin` as one file; it is a plug-in bundle.
3. Start Lightroom Classic. Choose **File → Plug-in Manager → Add**, select
   `StyleAI.lrplugin`, and enable it. The plug-in starts its backend when needed.
4. In Plug-in Manager, select StyleAI and open **Manage Local Models…**.
   Setup checks for SigLIP2 in your existing Hugging Face cache. If the
   model is missing, download it here and allow at least 12 GB free on the
   model-cache drive. The full snapshot is about 9.1 GB.
5. For **Learn From My Edits**, install [ExifTool](https://exiftool.org/)
   separately so the backend can extract embedded RAW/DNG previews. Make sure
   `exiftool -ver` prints a version. On Windows, put `exiftool.exe` on `PATH`
   before starting Lightroom; on macOS the backend also checks
   `/opt/homebrew/bin` and `/usr/local/bin`.
6. To describe existing photos with captions, titles, alt text or keywords,
   open **Manage Local Models…**. Select one of the three radio buttons under
   **Photo metadata (optional)**, then click **Save**.

   - **StyleAI · Built-in llama.cpp** runs inside StyleAI. Select Qwen2.5-VL
     3B (3.27 GB) or 7B (6.04 GB). StyleAI checks the Hugging Face cache for
     the model and its matching image projector. Click **Download** if files
     are missing. Wait for **Installed** before saving.
   - **Local OpenAI-compatible API (advanced)** shows the connection fields.
     Enter the **API base URL** (for example, `http://127.0.0.1:8080/v1`),
     the exact **Model ID** used by your server, and an **API key** if
     required. Enter the key without the Bearer prefix. **Test connection**
     uses a sample image and never sends a catalog photo. Lightroom stores
     the key in its encrypted password store when you save.
   - **Disabled** turns off generated metadata. Search and learned editing
     still work.

Only use a trusted server on the same computer that processes photos locally.
It must accept image input and JSON Schema. The server controls sampling and
output length. See [local model setup](https://github.com/RareLight/StyleAI/wiki/Help-Choosing-AI-Model)
for supported cache files and the complete API requirements.

## Upgrade an existing installation

1. In Plug-in Manager, find the current path to `StyleAI.lrplugin`. Extract
   the new ZIP to a separate folder. Keep a catalog backup and use **Data &
   Recovery** in Plug-in Manager to export a StyleAI backup if needed.
2. Quit Lightroom Classic. If the plug-in and backend already live in a
   dedicated release folder, rename that folder to keep it as a backup.
   Put the newly extracted folder at the original path. This keeps Lightroom's
   registered plug-in path and replaces the plug-in and backend together.
   For an older installation with the plug-in and backend in separate locations,
   add the new `StyleAI.lrplugin` in Plug-in Manager and disable the old entry.
3. Reopen the same Lightroom catalog. In **Plug-in Manager → StyleAI**,
   check that the background service is ready and SigLIP2 shows **Installed**.
   Use **Repair Background Service** if the service needs another start attempt.

StyleAI opens the same `styleai.db` beside the active catalog. Keep each
catalog in its own folder. The release folder contains only application files.
SigLIP2 is shared through your user model cache and is reused when its model
files are already present. Previous app-specific metadata settings become
**Disabled**. Select a new source in **Manage Local Models…** to resume
captioning. Changing this selection requires no reindexing or retraining.

## If the service is blocked

On macOS, after Gatekeeper blocks `styleai-server`, verify that you trust the
release. In **System Settings → Privacy & Security**, choose **Open Anyway**
for `styleai-server` if offered. Then retry from **Plug-in Manager → StyleAI →
Repair Background Service**. [Apple's Gatekeeper instructions](https://support.apple.com/en-us/102445)

For a trusted ZIP built on your Mac, you can extract it directly to a new
staging folder with macOS's built-in tool. Then follow the in-place upgrade
steps above with the whole staged folder.

```sh
ditto -x -k "/path/to/your/local-build.zip" "/path/to/new/StyleAI"
```

Do not use a third-party extractor that stamps its own quarantine flag on
everything it unpacks — some do this even when the ZIP itself is clean. Verify
with `xattr -r "path/to/StyleAI" | grep -c quarantine` before installing. If a
trusted local build is already installed and blocked, clearing the flag once
fixes it without re-signing:

```sh
xattr -dr com.apple.quarantine "/path/to/StyleAI"
```

On Windows, verify the publisher and release source before choosing **More
info → Run anyway** if SmartScreen offers it. If the service still fails,
check that the complete `styleai-server` folder is beside the plug-in and
that port `127.0.0.1:19819` is free.

## Sign a local macOS build

From the repository, sign the backend and its native libraries with an
Apple Development identity in your macOS Keychain.

```sh
bash scripts/build-local-release.sh --version local-signed
```

With one valid Apple Development identity, selection is automatic. With
several, run `security find-identity -v -p codesigning` and copy the full
40-character fingerprint next to the Apple Development certificate you want.
Replace `FINGERPRINT` below, then rerun the build.

```sh
git config --local styleai.developmentIdentity FINGERPRINT
```

This saves the preference only in this checkout. If the identity expires or
is removed, the build stops. Set a new fingerprint or clear the preference
with `git config --local --unset styleai.developmentIdentity`.

Apple Development signing is for local development. Gatekeeper's standard
approval for downloaded software requires Developer ID signing and
notarization. Extract your own local build directly from the build output
using the command above. [Apple's Developer ID guide](https://developer.apple.com/developer-id/)

## Build a notarized macOS ZIP

For distribution, build with a Developer ID Application certificate in
Keychain and a profile created with `xcrun notarytool store-credentials`.
Set `STYLEAI_MACOS_CODESIGN_IDENTITY` to the certificate identity and
`STYLEAI_MACOS_NOTARY_PROFILE` to the profile name, then run
`bash scripts/build-local-release.sh`. The build signs the frozen backend
with hardened runtime and releases the ZIP locally after Apple accepts that
archive. Gatekeeper can retrieve the notarization ticket online. The GitHub
workflow currently creates unnotarized artifacts. [Apple's notarization guide](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)

For troubleshooting, see https://github.com/RareLight/StyleAI/wiki/Troubleshooting.
