using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("架修物流规划系统 安装程序")]
[assembly: AssemblyProduct("架修物流规划系统")]
[assembly: AssemblyCompany("示范架修车间")]
[assembly: AssemblyVersion("2026.12.13.0")]
[assembly: AssemblyFileVersion("2026.12.13.0")]

namespace DepotInstaller
{
    static class Program
    {
        public const string AppName = "架修物流规划系统";
        public const string AppVersion = "v2026.12.13";
        public const string ExeName = "架修物流规划系统.exe";
        public const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\DepotLogisticsPlanner";

        [STAThread]
        static int Main(string[] args)
        {
            bool silent = false;
            bool createDesktop = true;
            bool createStartMenu = true;
            bool launchAfter = true;
            string customDir = null;

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i] ?? "";
                if (a.Equals("/S", StringComparison.OrdinalIgnoreCase) || a.Equals("--silent", StringComparison.OrdinalIgnoreCase))
                {
                    silent = true;
                    launchAfter = false;
                }
                else if (a.Equals("--no-shortcuts", StringComparison.OrdinalIgnoreCase))
                {
                    createDesktop = false;
                    createStartMenu = false;
                }
                else if (a.Equals("--no-launch", StringComparison.OrdinalIgnoreCase))
                {
                    launchAfter = false;
                }
                else if (a.StartsWith("--dir=", StringComparison.OrdinalIgnoreCase))
                {
                    customDir = a.Substring(6).Trim('"');
                }
                else if (a.Equals("--dir", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                {
                    customDir = args[++i].Trim('"');
                }
            }

            string targetDir = string.IsNullOrWhiteSpace(customDir) ? GetDefaultInstallDir() : Path.GetFullPath(customDir);

            if (silent)
            {
                try
                {
                    InstallEngine.RunInstall(
                        targetDir,
                        createDesktop,
                        createStartMenu,
                        (pct, msg) => Console.WriteLine(string.Format("[{0,3}%] {1}", pct, msg))
                    );
                    if (launchAfter)
                    {
                        InstallEngine.LaunchApp(targetDir);
                    }
                    return 0;
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine("INSTALL_ERROR: " + ex);
                    return 1;
                }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new InstallerForm(targetDir));
            return 0;
        }

        public static string GetDefaultInstallDir()
        {
            try
            {
                if (Directory.Exists(@"D:\"))
                {
                    string probe = Path.Combine(@"D:\", ".depot_probe_" + Process.GetCurrentProcess().Id);
                    try
                    {
                        File.WriteAllText(probe, "ok");
                        File.Delete(probe);
                        return @"D:\架修物流规划系统";
                    }
                    catch
                    {
                        // D:\ is not writable; fall back to LocalAppData
                    }
                }
            }
            catch { }
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(localApp, "Programs", AppName);
        }
    }

    static class InstallEngine
    {
        public static bool IsVcRedistInstalled()
        {
            string[] regPaths = new[]
            {
                @"SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64",
                @"SOFTWARE\WOW6432Node\Microsoft\VisualStudio\14.0\VC\Runtimes\x64"
            };
            foreach (string path in regPaths)
            {
                try
                {
                    using (RegistryKey key = Registry.LocalMachine.OpenSubKey(path))
                    {
                        if (key == null) continue;
                        object installedObj = key.GetValue("Installed");
                        object majorObj = key.GetValue("Major");
                        object minorObj = key.GetValue("Minor");
                        int installed = installedObj is int ? (int)installedObj : 0;
                        int major = majorObj is int ? (int)majorObj : 0;
                        int minor = minorObj is int ? (int)minorObj : 0;
                        if (installed == 1 && major >= 14 && minor >= 30)
                        {
                            return true;
                        }
                    }
                }
                catch { }
            }
            return false;
        }

        public static void RunInstall(string targetDir, bool desktopShortcut, bool startMenuShortcut, Action<int, string> report)
        {
            if (string.IsNullOrWhiteSpace(targetDir))
            {
                throw new InvalidOperationException("安装目录不能为空。");
            }
            targetDir = Path.GetFullPath(targetDir);
            string selfExe = Assembly.GetExecutingAssembly().Location;

            report(2, "正在校验安装包完整性…");
            using (FileStream fs = File.OpenRead(selfExe))
            using (SliceStream payloadStream = OpenEmbeddedZipStream(fs))
            using (ZipArchive archive = new ZipArchive(payloadStream, ZipArchiveMode.Read))
            {
                // 1. Auto-check & auto-install Microsoft VC++ 2015-2022 Redistributable (x64)
                report(6, "正在检测系统运行环境（Visual C++ 2015–2022 x64）…");
                ZipArchiveEntry vcEntry = archive.GetEntry("redist/vc_redist.x64.exe");
                if (IsVcRedistInstalled())
                {
                    report(12, "已检测到 Visual C++ 2015–2022 x64 运行库，跳过安装。");
                }
                else if (vcEntry != null)
                {
                    report(10, "未检测到最新 VC++ 运行库，正在自动安装（如弹出权限确认请点击「是」）…");
                    string tempDir = Path.Combine(Path.GetTempPath(), "DepotLogisticsSetup_" + Process.GetCurrentProcess().Id);
                    Directory.CreateDirectory(tempDir);
                    string vcPath = Path.Combine(tempDir, "vc_redist.x64.exe");
                    try
                    {
                        vcEntry.ExtractToFile(vcPath, true);
                        ProcessStartInfo psi = new ProcessStartInfo
                        {
                            FileName = vcPath,
                            Arguments = "/install /quiet /norestart",
                            UseShellExecute = true,
                            Verb = "runas",
                            WindowStyle = ProcessWindowStyle.Hidden
                        };
                        using (Process p = Process.Start(psi))
                        {
                            if (p != null)
                            {
                                p.WaitForExit();
                                if (p.ExitCode != 0 && p.ExitCode != 3010 && p.ExitCode != 1638)
                                {
                                    throw new InvalidOperationException("VC++ 运行库安装失败，退出码：" + p.ExitCode);
                                }
                            }
                        }
                        report(18, "Visual C++ 2015–2022 x64 运行库安装完成。");
                    }
                    finally
                    {
                        try { Directory.Delete(tempDir, true); } catch { }
                    }
                }

                // 2. Ensure target app is not locked by a running instance
                report(20, "正在检查目标目录及运行中进程…");
                Directory.CreateDirectory(targetDir);
                string exePath = Path.Combine(targetDir, Program.ExeName);
                StopRunningTargetExe(exePath);

                // 3. Extract app/* entries (never touching existing data/)
                List<ZipArchiveEntry> appEntries = new List<ZipArchiveEntry>();
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    if (entry.FullName.StartsWith("app/", StringComparison.OrdinalIgnoreCase) && !string.IsNullOrEmpty(entry.Name))
                    {
                        appEntries.Add(entry);
                    }
                }
                if (appEntries.Count == 0)
                {
                    throw new InvalidOperationException("安装包内缺少主程序文件，请重新下载安装包。");
                }

                report(24, string.Format("正在解压程序文件（共 {0} 项）到 {1} …", appEntries.Count, targetDir));
                for (int i = 0; i < appEntries.Count; i++)
                {
                    ZipArchiveEntry entry = appEntries[i];
                    string relPath = entry.FullName.Substring(4).Replace('/', Path.DirectorySeparatorChar);
                    if (relPath.StartsWith("data" + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                    {
                        // Never overwrite live user data folder
                        continue;
                    }
                    string destPath = Path.GetFullPath(Path.Combine(targetDir, relPath));
                    if (!destPath.StartsWith(targetDir, StringComparison.OrdinalIgnoreCase))
                    {
                        throw new InvalidOperationException("非法解压路径：" + relPath);
                    }
                    string parent = Path.GetDirectoryName(destPath);
                    if (!string.IsNullOrEmpty(parent))
                    {
                        Directory.CreateDirectory(parent);
                    }
                    entry.ExtractToFile(destPath, true);
                    if (i % 40 == 0 || i == appEntries.Count - 1)
                    {
                        int pct = 24 + (int)((i + 1) * 62.0 / appEntries.Count);
                        report(pct, string.Format("正在释放文件 ({0}/{1})…", i + 1, appEntries.Count));
                    }
                }

                // 4. Seed initial map-only DB if and only if user DB does not exist yet
                report(88, "正在初始化地图数据库（仅迁移地图数据，绝不覆盖已有业务库）…");
                string dataDir = Path.Combine(targetDir, "data");
                string liveDb = Path.Combine(dataDir, "logistics.sqlite3");
                string seedDb = Path.Combine(targetDir, "seed_data", "logistics.sqlite3");
                Directory.CreateDirectory(dataDir);
                if (!File.Exists(liveDb))
                {
                    if (File.Exists(seedDb))
                    {
                        File.Copy(seedDb, liveDb, false);
                        report(91, "已初始化预置场地图纸数据库（仅含地图数据，无其他历史脏数据）。");
                    }
                }
                else
                {
                    report(91, "检测到目标目录已有业务数据库 data\\logistics.sqlite3，已完整保留未覆盖。");
                }

                // 5. Write uninstaller script & registry entry
                report(93, "正在写入卸载程序与系统注册信息…");
                string uninstallCmd = WriteUninstaller(targetDir);
                RegisterUninstall(targetDir, exePath, uninstallCmd);

                // 6. Create shortcuts
                if (desktopShortcut)
                {
                    report(96, "正在创建桌面快捷方式…");
                    string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                    CreateShortcut(Path.Combine(desktop, Program.AppName + ".lnk"), exePath, targetDir, Program.AppName + " " + Program.AppVersion);
                }
                if (startMenuShortcut)
                {
                    report(98, "正在创建开始菜单快捷方式…");
                    string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                    string folder = Path.Combine(programs, Program.AppName);
                    Directory.CreateDirectory(folder);
                    CreateShortcut(Path.Combine(folder, Program.AppName + ".lnk"), exePath, targetDir, Program.AppName + " " + Program.AppVersion);
                    string manual = Path.Combine(targetDir, "操作手册.md");
                    if (File.Exists(manual))
                    {
                        CreateShortcut(Path.Combine(folder, "操作手册.lnk"), manual, targetDir, "架修物流规划系统操作手册");
                    }
                    CreateShortcut(Path.Combine(folder, "卸载 " + Program.AppName + ".lnk"), uninstallCmd, targetDir, "卸载 " + Program.AppName);
                }

                report(100, "安装完成！双击桌面「" + Program.AppName + "」即可启动。");
            }
        }

        private static SliceStream OpenEmbeddedZipStream(FileStream fs)
        {
            if (fs.Length < 20)
            {
                throw new InvalidOperationException("安装包文件不完整（缺少数据尾标）。");
            }
            fs.Seek(-20, SeekOrigin.End);
            byte[] footer = new byte[20];
            int read = fs.Read(footer, 0, 20);
            if (read != 20 || footer[16] != (byte)'T' || footer[17] != (byte)'Y' || footer[18] != (byte)'Z' || footer[19] != (byte)'1')
            {
                throw new InvalidOperationException("安装包载荷尾标无效，请重新下载完整安装包。");
            }
            long zipOffset = BitConverter.ToInt64(footer, 0);
            long zipLength = BitConverter.ToInt64(footer, 8);
            if (zipOffset <= 0 || zipLength <= 0 || zipOffset + zipLength > fs.Length - 20)
            {
                throw new InvalidOperationException("安装包内嵌载荷偏移异常，文件可能已损坏。");
            }
            return new SliceStream(fs, zipOffset, zipLength);
        }

        private static void StopRunningTargetExe(string exePath)
        {
            string procName = Path.GetFileNameWithoutExtension(exePath);
            try
            {
                foreach (Process p in Process.GetProcessesByName(procName))
                {
                    try
                    {
                        if (p.MainModule != null && string.Equals(p.MainModule.FileName, exePath, StringComparison.OrdinalIgnoreCase))
                        {
                            p.Kill();
                            p.WaitForExit(5000);
                        }
                    }
                    catch { }
                    finally { p.Dispose(); }
                }
            }
            catch { }
        }

        private static string WriteUninstaller(string targetDir)
        {
            string path = Path.Combine(targetDir, "卸载_架修物流规划系统.cmd");
            string content = "@echo off\r\n"
                + "chcp 65001 >nul\r\n"
                + "title 卸载 " + Program.AppName + "\r\n"
                + "echo ==============================================\r\n"
                + "echo   即将卸载 " + Program.AppName + " (" + Program.AppVersion + ")\r\n"
                + "echo   目录: %~dp0\r\n"
                + "echo ==============================================\r\n"
                + "set /p CONF=确认卸载主程序吗？(输入 Y 回车确认，其他键取消): \r\n"
                + "if /i not \"%CONF%\"==\"Y\" exit /b 0\r\n"
                + "taskkill /IM \"" + Program.ExeName + "\" /F >nul 2>nul\r\n"
                + "del /f /q \"%USERPROFILE%\\Desktop\\" + Program.AppName + ".lnk\" >nul 2>nul\r\n"
                + "rmdir /s /q \"%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\" + Program.AppName + "\" >nul 2>nul\r\n"
                + "reg delete \"HKCU\\" + Program.UninstallKey + "\" /f >nul 2>nul\r\n"
                + "del /f /q \"%~dp0" + Program.ExeName + "\" >nul 2>nul\r\n"
                + "del /f /q \"%~dp0操作手册.md\" >nul 2>nul\r\n"
                + "rmdir /s /q \"%~dp0_internal\" >nul 2>nul\r\n"
                + "rmdir /s /q \"%~dp0seed_data\" >nul 2>nul\r\n"
                + "echo.\r\n"
                + "echo 主程序与快捷方式已卸载。\r\n"
                + "echo 业务数据目录 %~dp0data 已为您保留，如需彻底清除请手动删除 data 文件夹。\r\n"
                + "pause\r\n";
            File.WriteAllText(path, content, new UTF8Encoding(false));
            return path;
        }

        private static void RegisterUninstall(string targetDir, string exePath, string uninstallCmd)
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(Program.UninstallKey))
                {
                    if (key == null) return;
                    key.SetValue("DisplayName", Program.AppName + " " + Program.AppVersion);
                    key.SetValue("DisplayVersion", Program.AppVersion);
                    key.SetValue("Publisher", "示范架修车间");
                    key.SetValue("InstallLocation", targetDir);
                    key.SetValue("DisplayIcon", exePath);
                    key.SetValue("UninstallString", "\"" + uninstallCmd + "\"");
                    key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                    key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                }
            }
            catch { }
        }

        private static void CreateShortcut(string lnkPath, string targetPath, string workingDir, string description)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null) return;
            object shell = Activator.CreateInstance(shellType);
            try
            {
                object shortcut = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnkPath });
                Type scType = shortcut.GetType();
                scType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut, new object[] { targetPath });
                scType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut, new object[] { workingDir });
                scType.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut, new object[] { description });
                scType.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
            }
            finally
            {
                System.Runtime.InteropServices.Marshal.FinalReleaseComObject(shell);
            }
        }

        public static void LaunchApp(string targetDir)
        {
            string exePath = Path.Combine(targetDir, Program.ExeName);
            if (!File.Exists(exePath)) return;
            Process.Start(new ProcessStartInfo
            {
                FileName = exePath,
                WorkingDirectory = targetDir,
                UseShellExecute = true
            });
        }
    }

    sealed class SliceStream : Stream
    {
        private readonly Stream _inner;
        private readonly long _offset;
        private readonly long _length;
        private long _pos;

        public SliceStream(Stream inner, long offset, long length)
        {
            _inner = inner;
            _offset = offset;
            _length = length;
            _pos = 0;
        }

        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return true; } }
        public override bool CanWrite { get { return false; } }
        public override long Length { get { return _length; } }
        public override long Position
        {
            get { return _pos; }
            set { Seek(value, SeekOrigin.Begin); }
        }

        public override void Flush() { }

        public override int Read(byte[] buffer, int offset, int count)
        {
            long remain = _length - _pos;
            if (remain <= 0) return 0;
            int toRead = (int)Math.Min(count, remain);
            _inner.Position = _offset + _pos;
            int n = _inner.Read(buffer, offset, toRead);
            _pos += n;
            return n;
        }

        public override long Seek(long offset, SeekOrigin origin)
        {
            long target;
            if (origin == SeekOrigin.Begin) target = offset;
            else if (origin == SeekOrigin.Current) target = _pos + offset;
            else target = _length + offset;
            if (target < 0 || target > _length) throw new ArgumentOutOfRangeException("offset");
            _pos = target;
            return _pos;
        }

        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    }

    sealed class InstallerForm : Form
    {
        private readonly TextBox _dirBox;
        private readonly Button _browseBtn;
        private readonly CheckBox _chkDesktop;
        private readonly CheckBox _chkStart;
        private readonly CheckBox _chkLaunch;
        private readonly ProgressBar _progress;
        private readonly TextBox _logBox;
        private readonly Button _installBtn;
        private readonly Button _closeBtn;
        private bool _installing;
        private bool _installed;

        public InstallerForm(string defaultDir)
        {
            Text = Program.AppName + " 安装向导（" + Program.AppVersion + "）";
            ClientSize = new Size(580, 440);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            Font = new Font("Microsoft YaHei UI", 9.5F);
            BackColor = Color.White;

            Panel header = new Panel
            {
                Dock = DockStyle.Top,
                Height = 76,
                BackColor = Color.FromArgb(20, 62, 118),
                Padding = new Padding(18, 14, 18, 10)
            };
            header.Controls.Add(new Label
            {
                Text = Program.AppName + "  " + Program.AppVersion,
                ForeColor = Color.White,
                Font = new Font("Microsoft YaHei UI", 14F, FontStyle.Bold),
                AutoSize = true,
                Location = new Point(18, 12)
            });
            header.Controls.Add(new Label
            {
                Text = "一键离线安装包 · 内置 OR-Tools 求解引擎、VC++ 运行库自动检测与场地图纸",
                ForeColor = Color.FromArgb(215, 232, 255),
                Font = new Font("Microsoft YaHei UI", 9F),
                AutoSize = true,
                Location = new Point(18, 44)
            });
            Controls.Add(header);

            Label lblNote = new Label
            {
                Text = "说明：本安装包仅预置场地图纸数据（不含历史排产或测试单据）；升级覆盖安装会自动保留已有 data\\logistics.sqlite3。",
                Location = new Point(20, 90),
                Size = new Size(540, 36),
                ForeColor = Color.FromArgb(60, 75, 95)
            };
            Controls.Add(lblNote);

            Label lblDir = new Label
            {
                Text = "安装目录：",
                Location = new Point(20, 134),
                AutoSize = true
            };
            Controls.Add(lblDir);

            _dirBox = new TextBox
            {
                Text = defaultDir,
                Location = new Point(20, 158),
                Size = new Size(446, 26)
            };
            Controls.Add(_dirBox);

            _browseBtn = new Button
            {
                Text = "浏览...",
                Location = new Point(474, 156),
                Size = new Size(86, 29)
            };
            _browseBtn.Click += (s, e) =>
            {
                using (FolderBrowserDialog dlg = new FolderBrowserDialog())
                {
                    dlg.Description = "选择 " + Program.AppName + " 安装目录";
                    dlg.SelectedPath = _dirBox.Text;
                    if (dlg.ShowDialog(this) == DialogResult.OK)
                    {
                        string chosen = dlg.SelectedPath;
                        if (!chosen.EndsWith(Program.AppName, StringComparison.OrdinalIgnoreCase))
                        {
                            chosen = Path.Combine(chosen, Program.AppName);
                        }
                        _dirBox.Text = chosen;
                    }
                }
            };
            Controls.Add(_browseBtn);

            _chkDesktop = new CheckBox { Text = "创建桌面快捷方式", Checked = true, AutoSize = true, Location = new Point(22, 196) };
            _chkStart = new CheckBox { Text = "创建开始菜单快捷方式", Checked = true, AutoSize = true, Location = new Point(188, 196) };
            _chkLaunch = new CheckBox { Text = "安装完成后立即启动系统", Checked = true, AutoSize = true, Location = new Point(378, 196) };
            Controls.Add(_chkDesktop);
            Controls.Add(_chkStart);
            Controls.Add(_chkLaunch);

            _progress = new ProgressBar
            {
                Location = new Point(20, 230),
                Size = new Size(540, 20),
                Minimum = 0,
                Maximum = 100
            };
            Controls.Add(_progress);

            _logBox = new TextBox
            {
                Location = new Point(20, 260),
                Size = new Size(540, 114),
                Multiline = true,
                ReadOnly = true,
                ScrollBars = ScrollBars.Vertical,
                BackColor = Color.FromArgb(248, 250, 252),
                Text = "准备就绪。点击「开始安装」后将自动检测系统运行环境并完成部署。" + Environment.NewLine
            };
            Controls.Add(_logBox);

            _installBtn = new Button
            {
                Text = "开始安装",
                Location = new Point(360, 388),
                Size = new Size(106, 34),
                BackColor = Color.FromArgb(20, 96, 200),
                ForeColor = Color.White,
                FlatStyle = FlatStyle.Flat
            };
            _installBtn.FlatAppearance.BorderSize = 0;
            _installBtn.Click += OnInstallClick;
            Controls.Add(_installBtn);

            _closeBtn = new Button
            {
                Text = "取消",
                Location = new Point(474, 388),
                Size = new Size(86, 34)
            };
            _closeBtn.Click += (s, e) =>
            {
                if (!_installing) Close();
            };
            Controls.Add(_closeBtn);
        }

        private async void OnInstallClick(object sender, EventArgs e)
        {
            if (_installed)
            {
                if (_chkLaunch.Checked)
                {
                    InstallEngine.LaunchApp(_dirBox.Text.Trim());
                }
                Close();
                return;
            }
            if (_installing) return;

            string targetDir = _dirBox.Text.Trim();
            bool desktop = _chkDesktop.Checked;
            bool startMenu = _chkStart.Checked;

            _installing = true;
            _dirBox.Enabled = false;
            _browseBtn.Enabled = false;
            _chkDesktop.Enabled = false;
            _chkStart.Enabled = false;
            _installBtn.Enabled = false;
            _closeBtn.Enabled = false;
            _logBox.Clear();

            Action<int, string> report = (pct, msg) =>
            {
                if (IsDisposed) return;
                BeginInvoke((Action)(() =>
                {
                    _progress.Value = Math.Max(0, Math.Min(100, pct));
                    _logBox.AppendText(msg + Environment.NewLine);
                }));
            };

            try
            {
                await Task.Run(() => InstallEngine.RunInstall(targetDir, desktop, startMenu, report));
                _installed = true;
                _installBtn.Text = _chkLaunch.Checked ? "完成并启动" : "完成";
                _installBtn.Enabled = true;
                _closeBtn.Text = "关闭";
                _closeBtn.Enabled = true;
            }
            catch (Exception ex)
            {
                _logBox.AppendText("安装失败：" + ex.Message + Environment.NewLine);
                MessageBox.Show(this, "安装过程中发生错误：\n" + ex.Message, Program.AppName, MessageBoxButtons.OK, MessageBoxIcon.Error);
                _dirBox.Enabled = true;
                _browseBtn.Enabled = true;
                _chkDesktop.Enabled = true;
                _chkStart.Enabled = true;
                _installBtn.Enabled = true;
                _closeBtn.Enabled = true;
            }
            finally
            {
                _installing = false;
            }
        }
    }
}
