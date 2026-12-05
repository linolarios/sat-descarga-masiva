; SAT-CFDI Contabilidad — instalador de Windows (Inno Setup 6), asistente en español de México.
;
; QUÉ INSTALA: el ejecutable congelado (onedir), un acceso en el menú de Inicio, un acceso
; opcional en el escritorio, y el desinstalador. Nada más.
;
; QUÉ NO TOCA: la configuración de la aplicación (%APPDATA%\sat-descarga) ni la carpeta de
; datos que el contador elige dentro de la propia aplicación. El desinstalador borra los
; archivos del programa y nada más: los libros, las credenciales y la configuración son del
; usuario, y una actualización los conserva porque nunca estuvieron en {app}.
;
; QUÉ NO PROMETE: este instalador NO está firmado con un certificado de código. Windows
; SmartScreen mostrará "Windows protegió su PC" la primera vez que se ejecute; el manual
; explica cómo continuar (Más información → Ejecutar de todas formas). Firmarlo es un
; requisito de liberación, no un detalle cosmético.
;
; Compilar:  iscc /DAppVersion=0.1.0 installer.iss   (o build.ps1, que lo hace todo)

#define AppName "SAT-CFDI Contabilidad"
#define AppExe "SAT-Descarga-Masiva.exe"
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{7B0E4C1D-5A2F-4B77-9C3E-D6A18F2C09B4}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=SAT-Descarga-Masiva-Setup-x64
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#AppExe}
SetupLogging=yes
CloseApplications=yes
RestartApplications=no
MinVersion=10.0

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

; Spanish.isl is Spain's Spanish. These are the strings a person actually reads during the
; wizard, written in the Mexican register the application itself uses ("equipo", not
; "ordenador"; "carpeta", not "directorio").
[Messages]
WelcomeLabel1=Bienvenido al instalador de [name]
WelcomeLabel2=Este asistente instalará [name/ver] en su equipo.%n%nSe recomienda cerrar los demás programas antes de continuar. La instalación no toca sus libros, su configuración ni sus credenciales.
SelectDirDesc=¿Dónde desea instalar [name]?
SelectDirLabel3=El programa se instalará en la siguiente carpeta. Puede aceptar la que se propone.
SelectDirBrowseLabel=Para elegir otra carpeta, haga clic en "Examinar".
ReadyLabel1=El asistente está listo para instalar [name] en su equipo.
FinishedHeadingLabel=Instalación terminada
FinishedLabel=[name] quedó instalado en su equipo.%n%nPara empezar, abra el programa y elija la carpeta donde están sus clientes.
FinishedLabelNoIcons=[name] quedó instalado en su equipo.
ConfirmUninstall=¿Desea quitar [name] de este equipo?%n%nSus libros, su configuración y sus credenciales NO se borrarán.
UninstalledAll=[name] se quitó de este equipo.%n%nSus libros y su configuración siguen en su carpeta de datos.
ClickNext=Haga clic en Siguiente para continuar, o en Cancelar para salir.
ButtonNext=Siguiente >
ButtonBack=< Atrás
ButtonInstall=Instalar
ButtonFinish=Finalizar

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "dist\SAT-Descarga-Masiva\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Only extracted if WebView2 turns out to be missing (see PrepareToInstall).
Source: "vendor\MicrosoftEdgeWebview2Setup.exe"; Flags: dontcopy

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Abrir {#AppName} ahora"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2ClientKey = 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2ExeName = 'msedgewebview2.exe';

function YesNo(Value: Boolean): String;
begin
  if Value then
    Result := 'yes'
  else
    Result := 'no';
end;

function WebView2VersionAt(RootKey: Integer; const SubKey: String): String;
var
  Value: String;
begin
  Result := '';
  if RegQueryStringValue(RootKey, SubKey, 'pv', Value) then
    Result := Value;
end;

{ The Evergreen runtime is machine-wide (HKLM, 32- and 64-bit views) or per-user (HKCU): all
  three are checked, because a runtime installed by a previous per-user install is still a
  runtime this application can use. }
function WebView2RegistryInstalled(): Boolean;
begin
  Result :=
    (WebView2VersionAt(HKLM, 'SOFTWARE\WOW6432Node\' + WebView2ClientKey) <> '') or
    (WebView2VersionAt(HKLM, WebView2ClientKey) <> '') or
    (WebView2VersionAt(HKCU, WebView2ClientKey) <> '');
end;

{ The runtime also lives on disk, under <program files>\Microsoft\EdgeWebView\Application\
  <version>\msedgewebview2.exe, and on some machines the registry key and the files disagree:
  the installer met one (a runner where the key read as absent, the bootstrapper then ran for
  a minute, and the setup refused to install a machine that had the runtime). Asking the disk
  as well is what keeps a false negative from blocking the whole installation. Both program
  files roots are searched because Edge products install under the 32-bit path even on x64. }
function WebView2Under(const Base: String): Boolean;
var
  FindRec: TFindRec;
begin
  Result := False;
  if not DirExists(Base) then
    exit;
  if not FindFirst(Base + '\*', FindRec) then
    exit;
  try
    repeat
      if DirExists(Base + '\' + FindRec.Name) and
         FileExists(Base + '\' + FindRec.Name + '\' + WebView2ExeName) then
      begin
        Result := True;
        break;
      end;
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

function WebView2RuntimeOnDisk(): Boolean;
begin
  Result :=
    WebView2Under(ExpandConstant('{commonpf}\Microsoft\EdgeWebView\Application')) or
    WebView2Under(ExpandConstant('{commonpf32}\Microsoft\EdgeWebView\Application'));
end;

function WebView2RuntimeInstalled(): Boolean;
begin
  Result := WebView2RegistryInstalled() or WebView2RuntimeOnDisk();
end;

function InstallWebView2(): Boolean;
var
  ResultCode: Integer;
  Ran: Boolean;
  Waited: Integer;
begin
  ExtractTemporaryFile('MicrosoftEdgeWebview2Setup.exe');
  Ran := Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install', '',
              SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Log('WebView2: bootstrapper ran=' + YesNo(Ran) + ' exit=' + IntToStr(ResultCode));
  if not Ran then
  begin
    Result := False;
    exit;
  end;
  { The runtime registers itself after the bootstrapper returns on some machines, so the
    question is asked again, once a second, before it is answered "no". }
  Result := WebView2RuntimeInstalled();
  Waited := 0;
  while (not Result) and (Waited < 15) do
  begin
    Sleep(1000);
    Waited := Waited + 1;
    Result := WebView2RuntimeInstalled();
  end;
  Log('WebView2: detected afterwards=' + YesNo(Result) + ' waited=' + IntToStr(Waited) + 's');
  { A bootstrapper that exits 0 is believed. Refusing to install on a machine that has the
    runtime is worse than installing on one that does not: the first blocks the product
    outright, and the second is a window that will not open, which the user can act on. }
  if (not Result) and (ResultCode = 0) then
  begin
    Log('WebView2: the bootstrapper reported success; continuing without detection.');
    Result := True;
  end;
end;

{ Runs before a single program file is copied: an install that cannot render a window is not
  an install. The message is in Spanish and says what to do, because the person reading it is
  a contador, not an administrator. It is only reached when the bootstrapper itself failed. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  Log('WebView2: registry=' + YesNo(WebView2RegistryInstalled()) +
      ' disk=' + YesNo(WebView2RuntimeOnDisk()));
  if WebView2RuntimeInstalled() then
    exit;
  if InstallWebView2() then
    exit;
  Result := 'No se pudo instalar el componente Microsoft Edge WebView2, que es el que dibuja '
    + 'la ventana de la aplicación.' + #13#10 + #13#10
    + 'Compruebe que este equipo tiene conexión a Internet y vuelva a ejecutar el instalador. '
    + 'Si el problema continúa, pida apoyo a quien administra el equipo.';
end;

{ The program is gone; the books are not. Said out loud so nobody goes looking for a backup
  they do not need — and so nobody assumes the uninstaller deleted their data. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    MsgBox('Se quitaron los archivos del programa.' + #13#10 + #13#10
      + 'Sus libros, su configuración y sus credenciales NO se borraron: siguen en su carpeta '
      + 'de datos y en su configuración de Windows. Si vuelve a instalar la aplicación, los '
      + 'encontrará como los dejó.', mbInformation, MB_OK);
end;
