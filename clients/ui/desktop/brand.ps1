# Clark's publisher on Windows, run by build.gradle.kts on the build machine.
# -Icon: replaces every icon of -Exe with icons\clark.ico (IExpress gives its setup wextract's icon).
# -Sign: signs -Exe (Authenticode, SHA-256) with the code-signing certificate of -Subject in Cert:\CurrentUser\My,
# made there on the first run (self-signed, 10 years). The subject is the Android release key's (scripts\build_apk.py).
param([Parameter(Mandatory)][string]$Exe, [string]$Icon, [switch]$Sign, [string]$Subject)
$ErrorActionPreference = 'Stop'

if ($Icon) {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
public static class ClarkIcon {
    [DllImport("kernel32", SetLastError = true, CharSet = CharSet.Unicode)] static extern IntPtr LoadLibraryEx(string f, IntPtr h, uint flags);
    [DllImport("kernel32")] static extern bool FreeLibrary(IntPtr h);
    delegate bool NameProc(IntPtr m, IntPtr type, IntPtr name, IntPtr p);
    delegate bool LangProc(IntPtr m, IntPtr type, IntPtr name, ushort lang, IntPtr p);
    [DllImport("kernel32")] static extern bool EnumResourceNames(IntPtr m, IntPtr type, NameProc f, IntPtr p);
    [DllImport("kernel32")] static extern bool EnumResourceLanguages(IntPtr m, IntPtr type, IntPtr name, LangProc f, IntPtr p);
    [DllImport("kernel32", SetLastError = true, CharSet = CharSet.Unicode)] static extern IntPtr BeginUpdateResource(string f, bool deleteAll);
    [DllImport("kernel32", SetLastError = true)] static extern bool UpdateResource(IntPtr h, IntPtr type, IntPtr name, ushort lang, byte[] data, uint size);
    [DllImport("kernel32", SetLastError = true)] static extern bool EndUpdateResource(IntPtr h, bool discard);
    static readonly IntPtr RT_ICON = (IntPtr)3, RT_GROUP_ICON = (IntPtr)14;

    // Every (type, id, lang) of the icons there are (wextract's are numbered; a named one would stay).
    static List<Tuple<IntPtr, IntPtr, ushort>> Existing(string exe) {
        var found = new List<Tuple<IntPtr, IntPtr, ushort>>();
        IntPtr m = LoadLibraryEx(exe, IntPtr.Zero, 0x2); // LOAD_LIBRARY_AS_DATAFILE
        if (m == IntPtr.Zero) throw new IOException("Cannot read " + exe);
        try {
            foreach (var type in new[] { RT_GROUP_ICON, RT_ICON })
                EnumResourceNames(m, type, (h, t, name, p) => {
                    if ((long)name >> 16 == 0) EnumResourceLanguages(h, t, name, (h2, t2, n2, lang, p2) => { found.Add(Tuple.Create(t2, n2, lang)); return true; }, IntPtr.Zero);
                    return true;
                }, IntPtr.Zero);
        } finally { FreeLibrary(m); }
        return found;
    }

    public static void Replace(string exe, string ico) {
        var old = Existing(exe);
        byte[] f = File.ReadAllBytes(ico);
        int count = BitConverter.ToUInt16(f, 4);
        IntPtr h = BeginUpdateResource(exe, false);
        if (h == IntPtr.Zero) throw new IOException("BeginUpdateResource failed: " + Marshal.GetLastWin32Error());
        foreach (var r in old) UpdateResource(h, r.Item1, r.Item2, r.Item3, null, 0);
        var group = new MemoryStream();
        group.Write(f, 0, 6); // reserved, type 1, count
        for (int i = 0; i < count; i++) {
            int e = 6 + 16 * i;
            int size = BitConverter.ToInt32(f, e + 8), offset = BitConverter.ToInt32(f, e + 12);
            byte[] image = new byte[size];
            Array.Copy(f, offset, image, 0, size);
            if (!UpdateResource(h, RT_ICON, (IntPtr)(i + 1), 0, image, (uint)size)) throw new IOException("UpdateResource failed: " + Marshal.GetLastWin32Error());
            group.Write(f, e, 12); // width .. bytes in resource
            group.Write(BitConverter.GetBytes((ushort)(i + 1)), 0, 2);
        }
        byte[] g = group.ToArray();
        if (!UpdateResource(h, RT_GROUP_ICON, (IntPtr)1, 0, g, (uint)g.Length)) throw new IOException("UpdateResource failed: " + Marshal.GetLastWin32Error());
        if (!EndUpdateResource(h, false)) throw new IOException("EndUpdateResource failed: " + Marshal.GetLastWin32Error());
    }
}
'@
    [ClarkIcon]::Replace($Exe, $Icon)
}

if ($Sign) {
    $cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object { $_.Subject -ceq $Subject -and $_.NotAfter -gt (Get-Date).AddDays(30) } |
        Sort-Object NotAfter -Descending | Select-Object -First 1
    if (-not $cert) {
        $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject $Subject -CertStoreLocation Cert:\CurrentUser\My `
            -KeyAlgorithm RSA -KeyLength 3072 -HashAlgorithm SHA256 -NotAfter (Get-Date).AddYears(10) -FriendlyName 'Clark code signing'
        Write-Host "Made the code-signing certificate $($cert.Thumbprint) ($Subject) in Cert:\CurrentUser\My"
    }
    # Status is UnknownError while the self-signed root is not trusted on this computer; the signature is in the file.
    Set-AuthenticodeSignature -FilePath $Exe -Certificate $cert -HashAlgorithm SHA256 | Out-Null
    $signer = (Get-AuthenticodeSignature -FilePath $Exe).SignerCertificate
    if (-not $signer -or $signer.Thumbprint -ne $cert.Thumbprint) { throw "Signing $Exe failed" }
}
