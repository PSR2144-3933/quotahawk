// The Python monitor owns the tray, index, and lifetime of this window host.
// WebView2 is created only when a window opens and disposed when it closes.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal sealed class QuotaHawk : ApplicationContext
{
    readonly Control dispatcher = new Control();
    readonly string origin;
    readonly string session;
    readonly string profile = Path.Combine(Environment.GetFolderPath(
        Environment.SpecialFolder.LocalApplicationData), "QuotaHawk", "WebView2");
    Dashboard main, focus;
    bool stopping;
    int received;

    [STAThread]
    static int Main(string[] args)
    {
        ushort port;
        if (args.Length != 1 || !UInt16.TryParse(args[0], out port) || port == 0) return 1;
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            using (var app = new QuotaHawk(port)) Application.Run(app);
            return Environment.ExitCode;
        }
        catch (Exception) { return 2; } // Ask the monitor to open its browser fallback.
    }

    QuotaHawk(ushort port)
    {
        origin = "http://127.0.0.1:" + port;
        session = Console.ReadLine();
        if (session == null || session.Length != 43) throw new InvalidDataException();
        dispatcher.CreateControl();
        new Thread(ReadCommands) { IsBackground = true }.Start();
    }

    // An anonymous pipe from the parent, never a public window-control service.
    void ReadCommands()
    {
        try
        {
            string line;
            while ((line = Console.ReadLine()) != null)
                dispatcher.BeginInvoke(new Action<string>(Receive), line);
        }
        catch (IOException) { }
        catch (InvalidOperationException) { return; }
        try { dispatcher.BeginInvoke(new Action(ExitThread)); }
        catch (InvalidOperationException) { }
    }

    void Receive(string view)
    {
        received++;
        Show(view);
    }

    void Closed(bool compact)
    {
        if (compact) focus = null;
        else main = null;
        // Parent closes our input only if it hasn't sent another open command.
        if (!stopping && focus == null && main == null) Console.WriteLine(received);
    }

    protected override void ExitThreadCore()
    {
        stopping = true;
        if (focus != null) focus.Close();
        if (main != null) main.Close();
        dispatcher.Dispose();
        base.ExitThreadCore();
    }

    void Show(string view)
    {
        if (stopping || (view != "focus" && view != "dashboard" && view != "notifications")) return;
        bool compact = view == "focus";
        Dashboard window = compact ? focus : main;
        if (window == null || window.IsDisposed)
        {
            window = new Dashboard(this, compact);
            if (compact) focus = window;
            else main = window;
            window.FormClosed += (s, e) => Closed(compact);
            window.Show();
        }
        if (window.WindowState == FormWindowState.Minimized) window.WindowState = FormWindowState.Normal;
        if (view == "notifications") window.Notifications();
        window.Activate();
    }

    sealed class Dashboard : Form
    {
        readonly QuotaHawk app;
        readonly bool compact;
        readonly WebView2 browser;
        bool notify, loaded;

        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

        internal Dashboard(QuotaHawk app, bool compact)
        {
            this.app = app;
            this.compact = compact;
            Text = compact ? "QuotaHawk · Focus view" : "QuotaHawk";
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            TopMost = compact;
            BackColor = Color.FromArgb(16, 19, 17);
            StartPosition = FormStartPosition.Manual;
            var area = Screen.FromPoint(Cursor.Position).WorkingArea;
            float scale;
            using (var graphics = Graphics.FromHwnd(IntPtr.Zero)) scale = graphics.DpiX / 96f;
            MinimumSize = new Size((int)((compact ? 320 : 500) * scale), (int)(330 * scale));
            ClientSize = new Size((int)((compact ? 396 : 1380) * scale), (int)((compact ? 440 : 900) * scale));
            Size = new Size(Math.Min(Width, area.Width - 24), Math.Min(Height, area.Height - 24));
            Location = compact ? new Point(area.Right - Width - 16, area.Top + 16)
                               : new Point(area.Left + (area.Width - Width) / 2, area.Top + (area.Height - Height) / 2);
            browser = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = BackColor,
                                    AllowExternalDrop = false };
            Controls.Add(browser);
        }

        protected override async void OnShown(EventArgs args)
        {
            base.OnShown(args);
            try
            {
                int dark = 1;
                DwmSetWindowAttribute(Handle, 20, ref dark, 4);
                var env = await CoreWebView2Environment.CreateAsync(null, app.profile);
                if (IsDisposed) return;
                await browser.EnsureCoreWebView2Async(env);
                if (IsDisposed) return;
                var core = browser.CoreWebView2;
                core.Settings.AreHostObjectsAllowed = false;
                core.Settings.IsWebMessageEnabled = false;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsGeneralAutofillEnabled = false;
                core.Settings.IsPasswordAutosaveEnabled = false;
                core.Settings.UserAgent += " QuotaHawkDesktop/1";
                // The web page never receives the desktop session key.
                core.AddWebResourceRequestedFilter(app.origin + "/api/*", CoreWebView2WebResourceContext.All);
                core.WebResourceRequested += (s, e) => {
                    Uri uri;
                    if (Uri.TryCreate(e.Request.Uri, UriKind.Absolute, out uri) && uri.UserInfo == "" &&
                        uri.GetLeftPart(UriPartial.Authority) == app.origin &&
                        uri.AbsolutePath.StartsWith("/api/", StringComparison.Ordinal))
                        e.Request.Headers.SetHeader("X-QuotaHawk-Session", app.session);
                };
                core.NavigationStarting += (s, e) => {
                    if (!IsLocal(e.Uri, compact ? "/focus" : "/") && !IsLocal(e.Uri, "/export.csv"))
                        e.Cancel = true;
                };
                core.NewWindowRequested += NewWindow;
                core.DownloadStarting += Download;
                core.DocumentTitleChanged += (s, e) => {
                    if (core.DocumentTitle.StartsWith("QuotaHawk")) Text = core.DocumentTitle;
                };
                core.NavigationCompleted += (s, e) => {
                    if (e.IsSuccess) {
                        loaded = true;
                        if (notify) Notifications();
                    }
                };
                core.Navigate(app.origin + (compact ? "/focus" : "/"));
                browser.Focus();
            }
            catch (Exception)
            {
                if (IsDisposed || app.stopping) return;
                Environment.ExitCode = 2;
                app.ExitThread();
            }
        }

        internal void Notifications()
        {
            notify = !loaded;
            if (loaded) browser.CoreWebView2.Navigate(app.origin + "/#notifications");
        }

        bool IsLocal(string address, string path)
        {
            Uri uri;
            return Uri.TryCreate(address, UriKind.Absolute, out uri) && uri.UserInfo == "" &&
                uri.GetLeftPart(UriPartial.Authority) == app.origin && uri.AbsolutePath == path;
        }

        void NewWindow(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            if (!e.IsUserInitiated) return;
            if (IsLocal(e.Uri, "/focus") || IsLocal(e.Uri, "/"))
            {
                BeginInvoke(new Action<string>(app.Show), IsLocal(e.Uri, "/focus") ? "focus" : "dashboard");
                return;
            }
            Uri link;
            if (Uri.TryCreate(e.Uri, UriKind.Absolute, out link) && link.Scheme == Uri.UriSchemeHttps &&
                link.UserInfo == "" && link.IsDefaultPort &&
                (link.Host == "developers.openai.com" || link.Host == "learn.chatgpt.com"))
            {
                try { Process.Start(new ProcessStartInfo(link.AbsoluteUri) { UseShellExecute = true }); }
                catch (System.ComponentModel.Win32Exception) { }
            }
        }

        void Download(object sender, CoreWebView2DownloadStartingEventArgs e)
        {
            if (!IsLocal(e.DownloadOperation.Uri, "/export.csv")) { e.Cancel = true; return; }
            // The native file picker must run after the WebView callback returns.
            var deferral = e.GetDeferral();
            BeginInvoke(new Action(() => {
                try
                {
                    using (var dialog = new SaveFileDialog {
                        Title = "Export usage", FileName = "quotahawk-usage.csv",
                        Filter = "CSV files (*.csv)|*.csv", DefaultExt = "csv", RestoreDirectory = true
                    })
                    {
                        if (dialog.ShowDialog(this) == DialogResult.OK) e.ResultFilePath = dialog.FileName;
                        else e.Cancel = true;
                    }
                }
                finally { deferral.Complete(); }
            }));
        }
    }
}
