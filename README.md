<p align="center">
  <img src="docs/screenshots/modanvil-home.jpg" alt="ModAnvil — Minecraft Mod Manager" width="100%">
</p>

<h1 align="center">ModAnvil</h1>

<p align="center">
  An intelligent Minecraft mod management and troubleshooting
  desktop application.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12+-3776AB?style=for-the-badge&logo=python&logoColor=white">
  <img src="https://img.shields.io/badge/PySide6-41CD52?style=for-the-badge&logo=qt&logoColor=white">
  <img src="https://img.shields.io/badge/Platform-Windows-0078D6?style=for-the-badge&logo=windows&logoColor=white">
  <img src="https://img.shields.io/badge/Minecraft-Java_Edition-62B47A?style=for-the-badge">
  <a href="https://github.com/NikzByte/modanvil/releases/latest">
    <img src="https://img.shields.io/badge/Download-v0.1.0-7C6FF6?style=for-the-badge&logo=github&logoColor=white">
  </a>
</p>

<br>

<h2>About ModAnvil</h2>

<p>
  ModAnvil is an all-in-one Minecraft Java Edition mod management
  and troubleshooting desktop application designed to simplify
  the experience of managing modded Minecraft.
</p>

<p>
  It combines intelligent error detection, AI-assisted diagnostics,
  automatic dependency management, mod updates, and safe repair
  tools into a single application.
</p>

<p>
  Whether you are experiencing crashes, missing dependencies,
  incompatible mods, or outdated files, ModAnvil helps you
  identify and resolve issues without manually inspecting
  hundreds of mod files.
</p>

<hr>

<h2>Installation</h2>

<p>
  <strong>Requirements:</strong> Windows 10 or Windows 11 (64-bit) and Minecraft Java Edition.
  No Python installation is required when using the prebuilt Windows installer or portable executable.
</p>

<h3>Option 1: Windows Installer (Recommended)</h3>

<ol>
  <li>
    Download <strong>ModAnvil-Setup-0.1.0.exe</strong> from the
    <a href="https://github.com/NikzByte/modanvil/releases/latest">GitHub Releases</a> page
    (<a href="https://github.com/NikzByte/modanvil/releases/download/v0.1.0/ModAnvil-Setup-0.1.0.exe">direct download</a>).
  </li>
  <li>
    Double-click <code>ModAnvil-Setup-0.1.0.exe</code> to start setup.
    <br>
    <em>Note: Because the app is not code-signed yet, Windows SmartScreen may show a warning — click <strong>More info</strong> &rarr; <strong>Run anyway</strong>.</em>
  </li>
  <li>Review and accept the <strong>Terms &amp; Conditions</strong>, choose your install directory, and finish the wizard.</li>
  <li>Launch <strong>ModAnvil</strong> from your Desktop shortcut or the Windows Start Menu.</li>
</ol>

<p>
  <strong>Uninstalling:</strong> Open <strong>Windows Settings &rarr; Apps &rarr; Installed apps</strong>, select <strong>ModAnvil</strong>, and click <strong>Uninstall</strong>. Your Minecraft worlds and mods will not be deleted.
</p>

<h3>Option 2: Portable Executable (No Install Required)</h3>

<ol>
  <li>
    Download <strong>ModAnvil.exe</strong> from the
    <a href="https://github.com/NikzByte/modanvil/releases/latest">GitHub Releases</a> page
    (<a href="https://github.com/NikzByte/modanvil/releases/download/v0.1.0/ModAnvil.exe">direct download</a>).
  </li>
  <li>Move <code>ModAnvil.exe</code> to any folder you prefer and double-click it to launch.</li>
  <li>Review and accept the <strong>Terms &amp; Conditions</strong> once on first launch.</li>
</ol>

<p>
  <em>Tip: You can review the Terms &amp; Conditions anytime inside the app under <strong>Settings &rarr; Preferences &rarr; View Terms &amp; Conditions</strong>.</em>
</p>

<h3>Option 3: Run from Source (Developers)</h3>

<p>Requires Python 3.12+ and Git.</p>

```powershell
# 1. Clone the repository
git clone https://github.com/NikzByte/modanvil.git
cd modanvil

# 2. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Launch ModAnvil
python main.py
```

<h4>Optional: Run Tests &amp; Build Executables</h4>

```powershell
# Run automated test suite
pytest

# Build standalone portable EXE -> dist\ModAnvil.exe
pip install pyinstaller
pyinstaller --clean --noconfirm modanvil.spec

# Build Windows Setup Installer -> dist\ModAnvil-Setup-0.1.0.exe (requires Inno Setup 6)
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" installer\modanvil.iss
```

<hr>

<h2>Features</h2>

<h3>🔍 Intelligent Mod Troubleshooting</h3>

<ul>
  <li>Analyze Minecraft crash reports and error logs.</li>
  <li>Detect missing dependencies and incompatible mods.</li>
  <li>Identify duplicate and corrupted mod files.</li>
  <li>Detect Minecraft version and mod loader mismatches.</li>
  <li>Receive clear explanations and recommended solutions.</li>
</ul>

<h3>🤖 AI-Powered Bug Investigation</h3>

<ul>
  <li>Describe Minecraft bugs using natural language.</li>
  <li>Investigate installed mods based on reported problems.</li>
  <li>Identify potentially responsible mods.</li>
  <li>Receive AI-assisted troubleshooting recommendations.</li>
  <li>Access guided and automatic repair options.</li>
</ul>

<h3>📦 Built-in Mod Manager</h3>

<ul>
  <li>Search, install, remove, enable, and disable mods.</li>
  <li>Browse and install mods through Modrinth.</li>
  <li>View mod versions, authors, and dependencies.</li>
  <li>Manage multiple Minecraft instances.</li>
  <li>Organize installed mods in one place.</li>
</ul>

<h3>🔗 Automatic Dependency Management</h3>

<ul>
  <li>Detect missing required dependencies.</li>
  <li>Install compatible dependencies automatically.</li>
  <li>Identify dependency version conflicts.</li>
  <li>Detect potentially unused dependencies.</li>
  <li>Protect shared dependencies from accidental removal.</li>
</ul>

<h3>⬆️ Automatic Mod Updates</h3>

<ul>
  <li>Check installed mods for available updates.</li>
  <li>Identify versions compatible with the selected instance.</li>
  <li>Update individual mods or multiple mods.</li>
  <li>Restore previous versions when necessary.</li>
</ul>

<h3>🛡️ Safe Repair and Backup System</h3>

<ul>
  <li>Create backups before modifying mod files.</li>
  <li>Preview proposed repairs before applying changes.</li>
  <li>Restore removed or replaced mods.</li>
  <li>Roll back unsuccessful updates and repairs.</li>
  <li>Maintain installation and repair history.</li>
</ul>

<hr>

<h2>Supported Mod Loaders</h2>

<table>
  <tr>
    <td align="center"><strong>Fabric</strong></td>
    <td align="center"><strong>Forge</strong></td>
    <td align="center"><strong>NeoForge</strong></td>
    <td align="center"><strong>Quilt</strong></td>
  </tr>
</table>

<hr>

<h2>Technology Stack</h2>

<table>
  <tr>
    <th>Component</th>
    <th>Technology</th>
  </tr>
  <tr>
    <td>Programming Language</td>
    <td>Python</td>
  </tr>
  <tr>
    <td>Desktop Framework</td>
    <td>PySide6</td>
  </tr>
  <tr>
    <td>Database</td>
    <td>SQLite</td>
  </tr>
  <tr>
    <td>AI Integration</td>
    <td>Gemini API</td>
  </tr>
  <tr>
    <td>Mod Repository</td>
    <td>Modrinth API</td>
  </tr>
  <tr>
    <td>Metadata Parsing</td>
    <td>JSON and TOML</td>
  </tr>
  <tr>
    <td>Error Detection</td>
    <td>Regex and Rule-Based Analysis</td>
  </tr>
  <tr>
    <td>File Management</td>
    <td>Pathlib, Shutil, Zipfile</td>
  </tr>
  <tr>
    <td>Packaging</td>
    <td>PyInstaller &amp; Inno Setup</td>
  </tr>
</table>

<hr>

<h2>How It Works</h2>

<ol>
  <li>Select a Minecraft Java Edition instance.</li>
  <li>Scan installed mods and read their metadata.</li>
  <li>Analyze versions, dependencies, and compatibility.</li>
  <li>Describe a bug or provide a crash report.</li>
  <li>Review detected issues and suspected causes.</li>
  <li>Choose guided troubleshooting or automatic repair.</li>
  <li>Preview and confirm proposed changes.</li>
  <li>Rescan the instance to verify the results.</li>
</ol>

<hr>

<h2>Privacy and Safety</h2>

<ul>
  <li>Users remain in control of their Minecraft files.</li>
  <li>Repairs require user confirmation.</li>
  <li>Backups protect files before modifications.</li>
  <li>AI integration is optional.</li>
  <li>Users can configure their own Gemini API key.</li>
  <li>Only relevant diagnostic information is sent to AI services.</li>
  <li>Mod files are inspected without executing them.</li>
  <li>AI-generated commands are not automatically executed.</li>
</ul>

<hr>

<h2>Disclaimer</h2>

<p>
ModAnvil is an independent personal project and is not affiliated with Mojang Studios, Microsoft, Minecraft, Modrinth, or any Minecraft mod loader.

</p>

<p align="center">
  <strong>ModAnvil</strong>
  <br>
  Manage. Maintain. Repair.
</p>
