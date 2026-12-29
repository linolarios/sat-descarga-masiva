; SAT-CFDI Contabilidad — instalador de Windows (Inno Setup 6), asistente en español de México.
;
; QUÉ INSTALA: el ejecutable congelado (onedir), un acceso en el menú de Inicio, un acceso
; opcional en el escritorio, y el desinstalador. Nada más.
;
; QUÉ NO TOCA: la configuración de la aplicación (%APPDATA%\sat-descarga) ni la carpeta de
; datos que el contador elige dentro de la propia aplicación. El desinstalador borra los
; archivos del programa y nada más: los libros, las credenciales y la configuración son del
; usuario, y una actualización los conserva porque nunca estuvieron en {app} (la aplicación
; congelada rechaza elegir una carpeta de datos dentro de {app}: inside_installation).
;
; REEMPLAZO LIMPIO: si ya hay una versión instalada, el instalador la desinstala en silencio
; antes de copiar los archivos nuevos (ningún archivo viejo sobrevive a la actualización), y
; avisa antes de poner una versión anterior encima de una más reciente.
;
; QUÉ NO PROMETE: este instalador NO está firmado con un certificado de código. Windows
; SmartScreen mostrará "Windows protegió su PC" la primera vez que se ejecute; el manual
; explica cómo continuar (Más información → Ejecutar de todas formas). Firmarlo es un
; requisito de liberación, no un detalle cosmético.
;
; Compilar:  iscc /DAppVersion=0.2.1 installer.iss   (o build.ps1, que lo hace todo)

#define AppName "SAT-CFDI Contabilidad"
#define AppExe "SAT-Descarga-Masiva.exe"
#ifndef AppVersion
  #define AppVersion "0.2.1"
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
; The running application holds both names (see packaging/windows/entry.py). Inno asks the
; user to close it while either exists; the Global\ name is seen by this elevated installer
; even when the application runs as a normal user, the plain one covers a machine that denies
; the application the Global\ namespace. CloseApplications (Restart Manager) still handles
; files in use, so the mutex is the reliable signal and not the only one.
AppMutex=SatCfdiContabilidad-7B0E4C1D,Global\SatCfdiContabilidad-7B0E4C1D
VersionInfoVersion={#AppVersion}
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

{ Dotted numeric comparison: 1 when A > B, -1 when A < B, 0 when equal. A suffix such as "rc1"
  is read as 0 for its part ("0.3.0rc1" compares as "0.3.0"); versions here are plain numbers. }
function VersionCompare(const A, B: String): Integer;
var
  Sa, Sb: String;
  Pa, Pb, Na, Nb: Integer;
begin
  Sa := A;
  Sb := B;
  Result := 0;
  repeat
    Pa := Pos('.', Sa);
    if Pa > 0 then
    begin
      Na := StrToIntDef(Copy(Sa, 1, Pa - 1), 0);
      Sa := Copy(Sa, Pa + 1, Length(Sa));
    end
    else
    begin
      Na := StrToIntDef(Sa, 0);
      Sa := '';
    end;
    Pb := Pos('.', Sb);
    if Pb > 0 then
    begin
      Nb := StrToIntDef(Copy(Sb, 1, Pb - 1), 0);
      Sb := Copy(Sb, Pb + 1, Length(Sb));
    end
    else
    begin
      Nb := StrToIntDef(Sb, 0);
      Sb := '';
    end;
    if Na > Nb then
    begin
      Result := 1;
      exit;
    end;
    if Na < Nb then
    begin
      Result := -1;
      exit;
    end;
  until (Sa = '') and (Sb = '');
end;

{ A value of the _is1 uninstall key Inno writes under the AppId: HKLM 64-bit view first, then
  the WOW6432Node view. AppId is constant on purpose: it is what makes a new build an upgrade
  of the old one and not a second, side-by-side product. }
function UninstallRegValue(const ValueName: String): String;
var
  Value: String;
begin
  Result := '';
  if RegQueryStringValue(HKLM,
      'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{7B0E4C1D-5A2F-4B77-9C3E-D6A18F2C09B4}_is1',
      ValueName, Value) then
    Result := Value
  else if RegQueryStringValue(HKLM,
      'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\{7B0E4C1D-5A2F-4B77-9C3E-D6A18F2C09B4}_is1',
      ValueName, Value) then
    Result := Value;
end;

function GetInstalledVersion(): String;
begin
  Result := UninstallRegValue('DisplayVersion');
end;

{ A fresh install asks nothing. An older build over a newer one asks once, and says the real
  risk: the installer cannot know what schema the newer version wrote into the user's data.
  A silent run (/SUPPRESSMSGBOXES) answers Yes: a scripted rollback is deliberate, and
  refusing it without a word is the worse failure. }
function InitializeSetup(): Boolean;
var
  Installed: String;
begin
  Result := True;
  Installed := GetInstalledVersion();
  if Installed = '' then
    exit;
  if VersionCompare(Installed, '{#AppVersion}') > 0 then
    if SuppressibleMsgBox(
        'Este equipo ya tiene una versión más reciente de {#AppName} (' + Installed + ').'
        + #13#10 + 'La que intenta instalar es la {#AppVersion}, anterior.' + #13#10 + #13#10
        + 'Una versión anterior podría no leer los datos creados por una versión más reciente.'
        + #13#10 + #13#10
        + '¿Desea instalar la versión anterior de todos modos?',
        mbConfirmation, MB_YESNO, IDYES) = IDNO then
      Result := False;
end;

{ Removes the previous version's program files (never the data folder, the configuration or the
  credentials: the uninstaller only knows the program folder). Runs silently and WAITS: the uninstaller
  relaunches itself from a temporary copy and returns at once, so Exec does not really wait.
  Polling until the _is1 key disappears is what keeps the old uninstaller from deleting files
  the new setup has just copied. A launch failure never aborts the install: ignoreversion
  already makes Inno overwrite the files. }
procedure UninstallPreviousVersion();
var
  Cmd, Exe, Params: String;
  P, ResultCode, Waited: Integer;
begin
  Cmd := UninstallRegValue('QuietUninstallString');
  if Cmd = '' then
    Cmd := UninstallRegValue('UninstallString');
  if Cmd = '' then
    exit;
  if Copy(Cmd, 1, 1) = '"' then
  begin
    P := Pos('"', Copy(Cmd, 2, Length(Cmd)));
    Exe := Copy(Cmd, 2, P - 1);
    Params := Trim(Copy(Cmd, P + 2, Length(Cmd)));
  end
  else
  begin
    Exe := Cmd;
    Params := '';
  end;
  Params := Params + ' /VERYSILENT /SUPPRESSMSGBOXES /NORESTART';
  Log('Previous version: uninstalling with ' + Exe + ' ' + Params);
  if not Exec(Exe, Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    Log('Previous version: could not launch the uninstaller; continuing (new files overwrite).');
    exit;
  end;
  Waited := 0;
  while (GetInstalledVersion() <> '') and (Waited < 120) do
  begin
    Sleep(500);
    Waited := Waited + 1;
  end;
  if GetInstalledVersion() <> '' then
    Log('Previous version: timed out after ' + IntToStr(Waited * 500) + ' ms (exit='
      + IntToStr(ResultCode) + '); continuing.')
  else
    Log('Previous version: removed after ' + IntToStr(Waited * 500) + ' ms (exit='
      + IntToStr(ResultCode) + ')');
end;

{ ssInstall comes after PrepareToInstall (WebView2) and before any file is copied. }
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    UninstallPreviousVersion();
end;

{ The program is gone; the books are not. Said out loud so nobody goes looking for a backup
  they do not need — and so nobody assumes the uninstaller deleted their data. Not said during
  the silent pre-uninstall of an upgrade: nobody is there to read it. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent()) then
    MsgBox('Se quitaron los archivos del programa.' + #13#10 + #13#10
      + 'Sus libros, su configuración y sus credenciales NO se borraron: siguen en su carpeta '
      + 'de datos y en su configuración de Windows. Si vuelve a instalar la aplicación, los '
      + 'encontrará como los dejó.', mbInformation, MB_OK);
end;
