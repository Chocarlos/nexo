from __future__ import annotations

_SCREENSHOT_TARGET_ENV = "NEXO_SCREENSHOT_TARGET"
_CLIPBOARD_SCRIPT = "Get-Clipboard -Raw"
_WINDOW_TITLE_SCRIPT = (
    "Add-Type @'\n"
    "using System;\n"
    "using System.Runtime.InteropServices;\n"
    "using System.Text;\n"
    "public static class Win32 {"
    ' [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();'
    ' [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);'
    "}\n"
    "'@; "
    "$h=[Win32]::GetForegroundWindow(); "
    "$sb=New-Object System.Text.StringBuilder 512; "
    "[void][Win32]::GetWindowText($h,$sb,$sb.Capacity); "
    "$sb.ToString()"
)
_SCREENSHOT_SCRIPT = (
    "$ErrorActionPreference='Stop'; "
    "$target=[Environment]::GetEnvironmentVariable('NEXO_SCREENSHOT_TARGET','Process'); "
    "if ([string]::IsNullOrWhiteSpace($target)) { throw 'Destino de captura no configurado.' }; "
    "$targetPath=[System.IO.Path]::GetFullPath($target); "
    "$parent=[System.IO.Path]::GetDirectoryName($targetPath); "
    "if ([string]::IsNullOrWhiteSpace($parent)) { throw 'Destino de captura invalido.' }; "
    "if (-not [System.IO.Directory]::Exists($parent)) { [void][System.IO.Directory]::CreateDirectory($parent) }; "
    "Add-Type -AssemblyName System.Windows.Forms; "
    "Add-Type -AssemblyName System.Drawing; "
    "$bounds=[System.Windows.Forms.Screen]::PrimaryScreen.Bounds; "
    "$bmp=New-Object System.Drawing.Bitmap $bounds.Width,$bounds.Height; "
    "$graphics=[System.Drawing.Graphics]::FromImage($bmp); "
    "try { "
    "$graphics.CopyFromScreen($bounds.Location,[System.Drawing.Point]::Empty,$bounds.Size); "
    "$bmp.Save($targetPath,[System.Drawing.Imaging.ImageFormat]::Png); "
    "Write-Output $targetPath "
    "} finally { $graphics.Dispose(); $bmp.Dispose() }"
)
