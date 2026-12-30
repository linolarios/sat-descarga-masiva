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

La aplicación congelada se niega (`inside_installation`) a que la carpeta de datos esté dentro de
la carpeta del programa, porque el reemplazo limpio la borraría.

## Reemplazo limpio de una versión anterior

- **Detecta** la instalación previa por la clave `_is1` del `AppId` (que no debe cambiar nunca:
  es lo que hace que Windows actualice en vez de instalar otro programa al lado).
- **Cierra la aplicación** si está abierta: la aplicación toma el mutex `AppMutex` (ver
  `entry.py`) y Inno pide cerrarla; con el asistente oculto, la instalación se cancela en vez de
  cerrarla a la fuerza. `CloseApplications` cubre los archivos en uso.
- **Desinstala la versión anterior en silencio** en `ssInstall`, antes de copiar nada, y espera a
  que termine (el desinstalador se relanza desde una copia temporal y regresa de inmediato). Si no
  puede lanzarlo, lo registra y sigue: `ignoreversion` sobrescribe igual.
- **Avisa** antes de poner una versión anterior sobre una más reciente, nombrando el riesgo (puede
  no leer datos de una versión más nueva). Con `/SUPPRESSMSGBOXES` contesta Sí.
- Solo quita lo que la versión anterior instaló: el desinstalador de Inno borra los archivos que
  registró y no hay `[UninstallDelete]` sobre `{app}`. Un archivo ajeno puesto a mano en la carpeta
  del programa sobrevive. La prueba de humo comprueba que el desinstalador anterior corrió y
  terminó antes de copiar los archivos nuevos.
- **Nunca toca** la carpeta de datos, la configuración ni las credenciales.
- Limitación: el desinstalador que corre es el de la versión *instalada*. Al subir desde la 0.2.1
  se verá una vez el aviso «Se quitaron los archivos del programa»; desde la versión siguiente ya
  es silencioso.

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
Chrome DevTools Protocol sobre el puerto que el host abre para la prueba: el puerto viaja en
`SAT_DESCARGA_REMOTE_DEBUGGING_PORT` y el host lo aplica a
`webview.settings['REMOTE_DEBUGGING_PORT']`. No se usa `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`:
pywebview construye su propio `AdditionalBrowserArguments`, así que WebView2 nunca lee esa
variable.

### El registro de arranque

La compilación es `console=False`: si el arranque revienta antes de que exista la ventana, la
excepción solo tiene un sitio a donde ir —un diálogo modal «Unhandled exception in script»— y el
proceso se queda vivo detrás de él. Nada en disco, nada en stderr, nada que la prueba de humo
pueda leer; por eso el síntoma fue «WebView2 nunca expuso una página» sin más.

`entry.py` escribe, **antes** de importar el paquete, los hechos del arranque, y si el arranque
muere de forma inesperada añade la traza **al mismo archivo**:

`%APPDATA%\sat-descarga\logs\startup-<UTC>.log`

- **Fuera de `Program Files`**, porque ahí no se puede escribir con una instalación normal.
- **No** bajo `SAT_DESCARGA_INSTALL_DIR`: un diagnóstico no debe mudarse con una variable que
  solo define el CI, o el archivo acabaría donde nadie lo busca.
- Contiene rutas, booleanos y conteos: si el ejecutable está congelado, dónde quedó `_MEIPASS`,
  si cada nombre de `RUNTIME_ASSETS` existe dentro del paquete, qué lista `default_source()`… y
  la traza. **Nunca** credenciales, llaves privadas ni contenido de CFDI.
- La salida limpia (`SystemExit`, incluido `0`) no se registra como falla: solo una muerte
  inesperada añade la traza, y la excepción se vuelve a lanzar para que el fallo siga a la vista.

Cuando el puerto no abre, `smoke_test.py` lee el `startup-*.log` más reciente y lo imprime junto
con el stderr del proceso (cuando ya terminó), de modo que el CI muestra la excepción real en vez
de «WebView2 never exposed a page».

La prueba arranca la aplicación **como la arranca un contador**: define `APPDATA` a una carpeta
temporal y borra de su entorno los cuatro overrides que mueven una instalación
(`SAT_DESCARGA_INSTALL_DIR`, `SAT_DESCARGA_DATA_ROOT`, `SAT_DESCARGA_DB_PATH`,
`SAT_DESCARGA_LAUNCH_DIR`). Sin ese borrado, el CI —que exporta `SAT_DESCARGA_INSTALL_DIR` para
la máquina de compilación— haría que la aplicación leyera una instalación vacía y la comprobación
del cliente sembrado no probaría nada.

Las **dos** formas de salir se prueban, porque son dos y una persona usa las dos: la primera
ventana se va con la tecla **Salir** (`S`) —bridge `exit` → página `shutdown` → host
`window.destroy()`, el camino de la propia aplicación— y la que sigue a la actualización se va con
la **X** de la barra de título, que es `WM_CLOSE` dirigido al **formulario** de la aplicación. Ese
detalle importa: un proceso WinForms tiene además ventanas de infraestructura de nivel superior
(`WindowsFormsParkingWindow` y compañía), y un mensaje enviado a una de ellas se ignora en
silencio, lo que parece «la aplicación no responde a la X» cuando en realidad es «la prueba cerró
la ventana equivocada». Por eso la ventana se elige por su título (`SAT-CFDI CONTABILIDAD`) y, si
no aparece, el fallo lista todas las ventanas del proceso con su clase y su título.

Antes de pulsar, la prueba le pregunta al bridge qué contesta para `S`
(`activate_menu`, que es de solo lectura: contesta `exit` sin tocar su máquina de estados). Esa
pregunta separa dos defectos que desde fuera se ven iguales —«esta compilación no contesta
`exit`» y «contestó y no se fue»—, y el código de salida por sí solo nunca los distingue. Después
del gesto, mientras espera, la prueba va anotando lo que hacen la ventana y la página, y manda una
segunda sonda al bridge: si contesta `BRIDGE_CLOSED` es que el cierre **sí** llegó y el proceso no
se fue; si contesta `ok`, es que la página nunca pidió cerrar. Un fallo se lee así:

```
the application did not leave after the Salir key (S): still running 90s later
timeline:
  t+  0.0s window=visible page=alive bridge='ready' status='SISTEMA LISTO' bridge after the gesture: no answer
  t+  3.4s window=hidden page=alive bridge='ready' status='SISTEMA LISTO' bridge after the gesture: error BRIDGE_CLOSED
reading: the bridge had already claimed the close, so the request did arrive: the process did not leave after it
windows: 'WindowsFormsParkingWindow' title='' visible=True; 'WinForms10.Window.808' title='SAT-CFDI CONTABILIDAD' visible=False
```

`window=hidden` no es un detalle: el *teardown* de pywebview esconde el formulario antes de salir,
así que una ventana escondida con proceso vivo dice que el cierre se recibió y el toolkit se quedó
a medio camino; una ventana ausente con proceso vivo dice lo contrario. Son defectos distintos en
capas distintas, y antes la prueba los reportaba con la misma frase.

`quit_paths_check.py` comprueba esa selección y las dos ramas en cualquier máquina, con Win32 y
CDP falsos (la ventana señuelo va primero, igual que en la realidad). Son siete propiedades: un
arranque que termina antes de exponer la página falla de inmediato nombrando su código de salida;
la ventana correcta es la que recibe el mensaje; sin formulario el fallo nombra el título y lista
lo que encontró; pulsar Salir no manda ningún mensaje de ventana; la X manda `WM_CLOSE` al
formulario y no pulsa Salir; una aplicación que acepta el gesto y no se va produce el informe con
la traza, la respuesta del bridge y todas las ventanas del proceso; y un arranque que murió antes
de la ventana arrastra el `startup-*.log` del ejecutable congelado —hechos y traza— junto al fallo
del puerto. Corre también en el CI de Windows, antes de la prueba de humo, porque es puro Python y
falla en un segundo:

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

Lo que sí se puede probar sin una máquina Windows está probado: `make desktop-smoke` abre una
ventana pywebview **real** (GTK, con `DISPLAY`) y la cierra **desde la página** —Salir →
`menu:activate` → bridge `exit` → `shutdown` → `window.destroy()` → `closed` → la vuelta del
bucle—, que es la misma cadena de cierre hasta el toolkit, incluido el hilo que pywebview levanta
para atender la llamada. Si esa prueba se cuelga, el cierre está roto de nuestro lado; si pasa, lo
que queda por explicar pertenece al backend de Windows (WinForms + WebView2) y no al host.

Las dos rutas se comprueban en momentos distintos, y el orden importa: `--setup` se exige **antes**
de ejecutarlo, `--app` se exige **después** de instalar, porque es el instalador quien deja ahí el
programa. Si el instalador termina con código 0 y el ejecutable no está en esa ruta, la prueba falla
nombrando la carpeta esperada, listando lo que sí quedó en ella y mostrando la cola del registro de
Inno: así «no se instaló» y «se instaló en otro lado» (`DefaultDirName`, `/DIR`, elevación) se
distinguen sin adivinar.

## El descargador independiente: `SAT-Descargar.exe`

Este es el otro ejecutable de la carpeta, y no comparte build con el anterior: es un programa de
terminal, no una ventana.

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build-descargar.ps1
```

Salida: `packaging\windows\dist\SAT-Descargar.exe`, **un solo archivo** (onefile, `console=True`).
El script también falla si aparece una carpeta `dist\SAT-Descargar\`, porque eso significaría un
build *onedir*.

### Por qué onefile aquí y onedir allá

No es una preferencia. El descargador toma su raíz de datos de `Path(sys.executable).parent`
cuando está congelado, es decir *la carpeta donde el contador dejó el ejecutable*. Con un build
onedir, `sys.executable` vive junto a `_internal\` **dentro** de la carpeta del programa, así que
las carpetas `<RFC>\identidad\` tendrían que anidarse ahí — y una actualización las borraría. Con
onefile, «déjalo junto a tus FIEL y haz doble clic» es literalmente cierto.

Los costos se aceptan y se documentan en `SAT-Descargar.spec`: ~45 MB, unos segundos de arranque en
frío mientras se descomprimen los catálogos, y más falsos positivos de antivirus/SmartScreen sin
firma. Lo último se arregla firmando el binario, no cambiando el empaquetado.

### Qué hace

- **Sin argumentos**: asistente. Muestra la raíz de datos (la carpeta del ejecutable), deja elegir
  el contribuyente entre las carpetas que existen, pide el rango de meses (`AAAA-MM`, ambos
  inclusive), toma la contraseña de la FIEL y descarga **emitidos y recibidos** de cada mes.
- **Con `--rfc`**: modo guion. `--data-root`, `--rfc`, `--desde` y `--hasta` son obligatorios; un
  conjunto incompleto sale con código 2 en vez de convertirse en preguntas. `--ambiente pruebas`
  solo existe aquí.

La contraseña se toma de `identidad\<RFC>.clave.txt` si existe (se recorta **solo** el fin de
línea: una contraseña puede empezar o terminar con espacios) o se pide sin eco con `getpass`.

La evidencia queda en `<raíz>\<RFC>\source\`: `raw\<sha256>.zip` con su `.manifest.json`, y
`extracted\<ingreso|egreso|traslado|pago>\<uuid>.xml`. Una segunda corrida del mismo mes no cambia
nada: el nombre del artefacto es su hash y nada se sobrescribe. No se crea ninguna base de datos.

### Códigos de salida

| código | significado |
| --- | --- |
| `0` | todas las combinaciones mes × dirección terminaron (incluye «sin CFDI») |
| `1` | se conservó lo descargado, pero alguna combinación no terminó (pendiente, partición, error del SAT) |
| `2` | argumentos inválidos, carpeta inexistente o FIEL no lista |
| `130` | interrumpido por el usuario |

El CI (`windows-downloader.yml`) compila el `.exe`, comprueba que sea **un** archivo, ejecuta
`--version` y `--help`, y verifica el rechazo de un argv parcial y de una instalación ausente.

