# Generate a self-signed code-signing certificate for ppkg signing.
# Run once on the build machine. Then use signing.pfx with build.cmd.
param(
    [string]$Subject = "CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US",
    [string]$Password = "ppkg"
)
$cert = New-SelfSignedCertificate -Type CodeSigningCert `
    -Subject $Subject `
    -NotAfter (Get-Date).AddYears(5) `
    -CertStoreLocation Cert:\CurrentUser\My `
    -KeyUsage DigitalSignature `
    -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3")
$pwd = ConvertTo-SecureString -String $Password -AsPlainText -Force
Export-PfxCertificate -Cert $cert -FilePath ".\signing.pfx" -Password $pwd | Out-Null
Export-Certificate -Cert $cert -FilePath ".\signing.cer" | Out-Null
Write-Host "[+] Created signing.pfx (password: $Password)"
Write-Host "    Install signing.cer in target's Trusted People store for trusted apply"
