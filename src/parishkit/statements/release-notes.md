<!-- pyml disable-num-lines 3 first-line-heading -->
<!-- Added to each Statements release's notes by
     .github/workflows/statements.yml, after Release Please's changes. -->
**Download the file for your computer, then double-click it.** Nothing
needs to be installed.

- **Windows:** `ParishKit-Statements-…-Windows.exe`
- **Mac with Apple Silicon (M1 or later):**
  `ParishKit-Statements-…-macOS-AppleSilicon.zip`
- **Mac with an Intel processor:** `ParishKit-Statements-…-macOS-Intel.zip`

To tell which kind of Mac you have, open the Apple menu, then **About This
Mac**: "Chip" means Apple Silicon; "Processor" means Intel.

The apps are not signed, so the first time you open one, your computer
warns you about it:

- **Windows:** in the "Windows protected your PC" window, click **More
  info**, then **Run anyway**.
- **macOS:** after macOS says that it cannot open the app, open **System
  Settings**, then **Privacy & Security**, scroll down, and click **Open
  Anyway** next to "ParishKit Statements".

After that, the app opens normally. `SHA256SUMS` holds each file's
checksum, and each file has a
[build provenance attestation](https://docs.github.com/en/actions/concepts/security/artifact-attestations)
(`gh attestation verify FILE --repo epiphany40223/parishkit`).
