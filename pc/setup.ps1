# Установка iPhone Remote: зависимости Python и go-ios для Windows.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "1/3 Проверяю Python..."
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { throw "Python не найден. Установите Python 3.10+ с python.org (галочка 'Add to PATH')." }

Write-Host "2/3 Ставлю зависимости (requests, pillow)..."
python -m pip install --upgrade --quiet -r requirements.txt

Write-Host "3/3 Скачиваю go-ios..."
New-Item -ItemType Directory -Force tools | Out-Null
$zip = Join-Path $env:TEMP "go-ios-win.zip"
Invoke-WebRequest "https://github.com/danielpaulus/go-ios/releases/latest/download/go-ios-win.zip" -OutFile $zip
Expand-Archive $zip -DestinationPath tools -Force
Remove-Item $zip

$amds = Get-Service -Name "Apple Mobile Device Service" -ErrorAction SilentlyContinue
if (-not $amds) {
  Write-Warning "Не найден драйвер Apple. Установите 'Apple Devices' из Microsoft Store (или iTunes), иначе айфон не будет виден."
}
# go-ios подписывает образ разработчика через gs.apple.com, а его цепочка заканчивается
# на Apple Root CA, которого нет в хранилище Windows. Добавляем его для текущего пользователя.
$appleRootThumb = "611E5B662C593A08FF58D14AE22452D198DF6C60"
$have = Get-ChildItem Cert:\CurrentUser\Root, Cert:\LocalMachine\Root | Where-Object Thumbprint -eq $appleRootThumb
if (-not $have) {
  Write-Host "Добавляю Apple Root CA в доверенные (Windows спросит подтверждение)..."
  $cer = Join-Path $env:TEMP "AppleRootCA.cer"
  Invoke-WebRequest "https://www.apple.com/appleca/AppleIncRootCertificate.cer" -OutFile $cer
  $cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $cer
  if ($cert.Thumbprint -ne $appleRootThumb) { throw "Неверный отпечаток сертификата Apple: $($cert.Thumbprint)" }
  Import-Certificate -FilePath $cer -CertStoreLocation Cert:\CurrentUser\Root | Out-Null
  Remove-Item $cer
}

Write-Host "Готово. Запуск: start.bat"
