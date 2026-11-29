using System;
using System.IO;
using System.Diagnostics;
using System.Windows.Forms;

namespace AutoKoreaVPNLauncher
{
    static class Program
    {
        [STAThread]
        static void Main()
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            
            // 1. Kiem tra neu file .exe nam ngay trong thu muc AUTO_VPN
            string localMainApp = Path.Combine(baseDir, "main_app.py");
            string localPythonw = Path.Combine(baseDir, "runtime", "pythonw.exe");
            
            // 2. Kiem tra neu file .exe nam ngoai thu muc AUTO_VPN
            string subDir = Path.Combine(baseDir, "AUTO_VPN");
            string subMainApp = Path.Combine(subDir, "main_app.py");
            string subPythonw = Path.Combine(subDir, "runtime", "pythonw.exe");

            string targetDir = null;
            string pythonExe = null;
            string scriptPath = null;

            if (File.Exists(localMainApp) && File.Exists(localPythonw))
            {
                targetDir = baseDir;
                pythonExe = localPythonw;
                scriptPath = localMainApp;
            }
            else if (File.Exists(subMainApp) && File.Exists(subPythonw))
            {
                targetDir = subDir;
                pythonExe = subPythonw;
                scriptPath = subMainApp;
            }
            else
            {
                // Tim bat ky thu muc con nao chua main_app.py va runtime\pythonw.exe
                try
                {
                    foreach (string dir in Directory.GetDirectories(baseDir))
                    {
                        string checkApp = Path.Combine(dir, "main_app.py");
                        string checkPy = Path.Combine(dir, "runtime", "pythonw.exe");
                        if (File.Exists(checkApp) && File.Exists(checkPy))
                        {
                            targetDir = dir;
                            pythonExe = checkPy;
                            scriptPath = checkApp;
                            break;
                        }
                    }
                }
                catch { }
            }

            if (targetDir == null)
            {
                MessageBox.Show(
                    "Khong tim thay thu muc ung dung AUTO_VPN chua 'main_app.py' va 'runtime\\pythonw.exe'.\n\n" +
                    "Vui long dat file AutoKoreaVPN.exe cung cap hoac ngay ben trong thu muc AUTO_VPN.",
                    "Auto Korea VPN - Khong tim thay thu muc ung dung",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return;
            }

            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = pythonExe;
                psi.Arguments = "\"" + scriptPath + "\"";
                psi.WorkingDirectory = targetDir;
                psi.UseShellExecute = true;
                psi.Verb = "runas"; // Tu dong xin quyen Administrator (UAC)

                Process.Start(psi);
            }
            catch (Exception ex)
            {
                // Bo qua neu nguoi dung bam Cancel tren hop thoai UAC
                if (!ex.Message.Contains("canceled by the user") && !ex.Message.Contains("bị hủy bỏ"))
                {
                    MessageBox.Show(
                        "Loi khoi chay ung dung: " + ex.Message,
                        "Loi",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                }
            }
        }
    }
}
