# Windows: el ejecutable y el instalador

Esta carpeta es todo lo que hay entre el paquete de Python y un contador que hace doble clic.
Nada de aquí se ejecuta en Linux ni en macOS: PyInstaller y Inno Setup son herramientas de
Windows, y el motor de la ventana en Windows es Edge WebView2, que no se puede probar en otro
sistema. El CI lo compila en `windows-latest`.

## Compilar

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
```

El script, en orden:

1. crea un virtualenv en `build\windows\venv`;
2. construye el **wheel** del proyecto (`hatchling`);
3. instala **ese wheel** en el virtualenv (con el extra `desktop`), no el checkout;
4. congela con PyInstaller desde el paquete instalado (`SAT-Descarga-Masiva.spec`);
5. descarga el *bootstrapper* Evergreen de WebView2 si no está en `vendor\`;
6. compila el asistente con Inno Setup (`installer.iss`).

Salidas:

- `packaging\windows\dist\SAT-Descarga-Masiva\` — la aplicación congelada (**onedir**).
- `packaging\windows\Output\SAT-Descarga-Masiva-Setup-x64.exe` — el instalador.

Ninguna de las dos se versiona: `dist/`, `Output/` y `vendor/` están en `.gitignore`.

## Por qué onedir y por qué desde el wheel

- **onedir, no onefile.** Un `onefile` se descomprime en una carpeta temporal en cada arranque:
  arranca más lento, los antivirus lo marcan con más frecuencia, y esa copia descomprimida sería
  un segundo lugar del que la aplicación podría leer su página.
- **desde el wheel.** El frontend es *package data* (`sat_descarga_masiva/desktop/_assets/`).
  Congelar el checkout produciría un ejecutable que todavía busca un repositorio al arrancar; es
  justo el defecto que el Paso 0 eliminó. `check_wheel.py` prueba ese contrato en un virtualenv
  limpio, fuera del repositorio.
- **sin GTK ni Qt.** `platform_backend.select_backend` responde `edgechromium` en `win32`; cargar
  un segundo toolkit serían ~100 MB de superficie que nadie puede alcanzar.

## Qué pregunta el asistente

Bienvenida → carpeta de instalación (con una propuesta, `C:\Program Files\SAT-CFDI Contabilidad`)
→ accesos directos (menú de Inicio; el del escritorio es **opcional** y viene desmarcado) →
instalar → finalizar con la casilla **Abrir SAT-CFDI Contabilidad ahora**. No pregunta por la
carpeta de datos ni por el contribuyente: eso lo hace la aplicación en su primer arranque, con su
propio selector nativo, y no se reimplementa aquí.

## WebView2

`PrepareToInstall` en `installer.iss` responde a una sola pregunta —¿este equipo puede dibujar la
ventana?— consultando **dos fuentes**, porque una sola miente:

1. **El registro**: el runtime Evergreen se anuncia bajo `EdgeUpdate\Clients\{F3017226-…}` en
   HKLM (vista de 32 y de 64 bits) y en HKCU, que es lo que documenta Microsoft.
2. **El disco**: `<program files>\Microsoft\EdgeWebView\Application\<versión>\msedgewebview2.exe`,
   en las dos raíces de *program files* (los productos de Edge se instalan bajo la ruta de 32 bits
   incluso en x64).

La segunda existe porque la primera dio un falso negativo en un equipo que sí tenía el runtime: la
instalación se detuvo sin copiar un solo archivo. Si falta de verdad, extrae
`vendor\MicrosoftEdgeWebview2Setup.exe`, lo ejecuta con `/silent /install`, registra en el log de
Inno el código de salida del *bootstrapper* y vuelve a preguntar una vez por segundo durante 15
segundos (el runtime se registra tarde en algunos equipos). Solo entonces decide:

- detectado → sigue;
- el *bootstrapper* salió con 0 → sigue igualmente y lo anota en el log: negarse a instalar en un
  equipo que sí tiene el runtime bloquea el producto, mientras que instalar en uno que no lo tiene
  deja una ventana que no abre, que el usuario puede resolver;
- el *bootstrapper* falló → **detiene la instalación** con un mensaje en español que dice qué
  hacer.

Nunca cae a un motor obsoleto, y cada rama queda escrita en el log del instalador
(`/LOG=…`, que el asistente ya deja activado con `SetupLogging=yes`) con las líneas
`WebView2: registry=… disk=…` y `WebView2: bootstrapper ran=… exit=…`.

Límite honesto: el *bootstrapper* descarga el runtime, así que un equipo **sin Internet** y sin
WebView2 no puede completar la instalación. Windows 10 y 11 actualizados ya lo traen, así que el
caso es raro; si aparece, se resuelve instalando el runtime con el instalador *Evergreen Standalone*
(`https://go.microsoft.com/fwlink/p/?LinkId=2124701`) y volviendo a ejecutar el asistente.

## Dónde viven los datos

| Qué | Dónde | ¿Lo toca el instalador? |
|---|---|---|
| El programa | `C:\Program Files\SAT-CFDI Contabilidad` | Sí: es lo único que instala y lo único que quita el desinstalador |
| La configuración | `%APPDATA%\sat-descarga\configuracion.conf` | No |
| Los libros y la evidencia | La carpeta que el contador elige dentro de la aplicación | No |
| La contraseña de la e.firma | El almacén de credenciales de Windows | No |

Una actualización reemplaza los archivos del programa y conserva todo lo demás; el desinstalador
borra `{app}` y avisa, al terminar, que los libros y la configuración siguen ahí. No hay ninguna
opción que borre datos del usuario, ni siquiera escondida.

## Firma de código: pendiente, y se dice

**El instalador no está firmado.** Windows SmartScreen mostrará "Windows protegió su PC" la
primera vez que se ejecute, con el editor como desconocido; la persona tiene que elegir **Más
información → Ejecutar de todas formas**. Eso es feo y asusta a un usuario no técnico, así que
firmar con un certificado de código (idealmente EV, o con reputación acumulada) es un **requisito
de liberación**, no un adorno. El manual de usuario lo explica en el capítulo 3.

Firmar, cuando exista el certificado, es una línea en `build.ps1`:

```powershell
signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a <archivo>
```

## Prueba de humo

`smoke_test.py` instala, abre, usa una pantalla, cierra con `WM_CLOSE`, actualiza encima y vuelve a
abrir sin configuración para comprobar el estado de bienvenida. Habla con la aplicación por el
Chrome DevTools Protocol sobre el puerto de depuración que WebView2 honra en
`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`.

Las **dos** formas de salir se prueban, porque son dos y una persona usa las dos: la primera
ventana se va con la tecla **Salir** (`S`) —bridge `exit` → página `shutdown` → host
`window.destroy()`, el camino de la propia aplicación— y la que sigue a la actualización se va con
la **X** de la barra de título, que es `WM_CLOSE` dirigido al **formulario** de la aplicación. Ese
detalle importa: un proceso WinForms tiene además ventanas de infraestructura de nivel superior
(`WindowsFormsParkingWindow` y compañía), y un mensaje enviado a una de ellas se ignora en
silencio, lo que parece «la aplicación no responde a la X» cuando en realidad es «la prueba cerró
la ventana equivocada». Por eso la ventana se elige por su título (`SAT-CFDI CONTABILIDAD`) y, si
no aparece, el fallo lista todas las ventanas del proceso con su clase y su título.

`quit_paths_check.py` comprueba esa selección y las dos ramas en cualquier máquina, con Win32 y
CDP falsos (la ventana señuelo va primero, igual que en la realidad):

```powershell
python packaging\windows\quit_paths_check.py
```

```powershell
python -m pip install -r packaging\windows\requirements-ci.txt
python packaging\windows\smoke_test.py `
  --setup packaging\windows\Output\SAT-Descarga-Masiva-Setup-x64.exe `
  --app "C:\Program Files\SAT-CFDI Contabilidad\SAT-Descarga-Masiva.exe"
```

No cubre el selector nativo de carpetas (necesita un clic en un diálogo del sistema) ni una
descarga real contra el SAT (necesita una FIEL y red).

Las dos rutas se comprueban en momentos distintos, y el orden importa: `--setup` se exige **antes**
de ejecutarlo, `--app` se exige **después** de instalar, porque es el instalador quien deja ahí el
programa. Si el instalador termina con código 0 y el ejecutable no está en esa ruta, la prueba falla
nombrando la carpeta esperada, listando lo que sí quedó en ella y mostrando la cola del registro de
Inno: así «no se instaló» y «se instaló en otro lado» (`DefaultDirName`, `/DIR`, elevación) se
distinguen sin adivinar.
