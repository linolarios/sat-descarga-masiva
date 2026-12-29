// M6-DESKTOP-UI (step 10) — the five screens, drawn from the application's own answers.
//
// One panel, five payloads. The module knows *nothing* about the engine: it asks the
// bridge for a screen (`screen_query`) and for the one action that screen ships
// (`screen_action`), then draws exactly what came back. Every number on this panel is a
// number the application reported — there is no fallback, no default count and no
// "probably fine", because a screen that invented one would be the one thing this
// milestone forbids.
//
// Four rules, and each of them is visible in the code below:
//
// - **The port's vocabulary, the page's words.** `available`, `detail`, `status`,
//   `outcome` and `reason` are codes. `COPY` turns a code into es-MX; a code this build
//   does not know is shown as-is rather than guessed at.
// - **An operation is watched, not assumed.** `run` answers "accepted", not "done", so
//   the panel polls `get_progress` until the operation stops running and then draws the
//   report. A run that fails is *drawn*, because the report is the explanation.
// - **Doubt is drawn as doubt.** An unknown status, a missing view, a code the build does
//   not ship: none of them may look like success. The pessimistic branch is the default.
// - **Nothing is held that the application did not say.** Closing a screen throws the
//   view away; reopening re-reads it. A cached panel would eventually disagree with the
//   run behind it.
(function () {
  "use strict";

  var bridge = window.SatBridge;
  var render = window.SatRender;

  //: How often a running operation is polled. A poll is a read, so its cost is a request.
  var POLL_MS = 250;

  //: The panel's own month table. It may not lean on `clock.js`: naming a month is a
  //: presentation of a period, and the clock owns the *instant* — two jobs, two tables.
  var MESES = ["ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC"];

  //: Menu key → screen name (the wire vocabulary of `application/ports/desktop_screens.py`).
  var SCREENS = {
    D: "download",
    P: "process",
    H: "history",
    V: "verify",
    C: "configure",
    A: "accounts"
  };

  //: The one action each screen ships; history ships none (opening a record is a query).
  //: `accounts` lists `generate` first (the screen offers four, driven by buttons: §10a).
  var ACTIONS = {
    download: "run",
    process: "run",
    verify: "run",
    configure: "save",
    accounts: "generate"
  };

  var TITLES = {
    accounts: "CATÁLOGO DE CUENTAS",
    download: "DESCARGAR DEL SAT",
    process: "PROCESAR PERIODO",
    history: "HISTORIAL DE PROCESOS",
    verify: "VERIFICAR SISTEMA",
    configure: "CONFIGURACIÓN"
  };

  //: Field labels for the configuration screen, and the reason codes a save can answer.
  var FIELD_NAMES = {
    carpeta_datos: "CARPETA DE DATOS",
    cliente: "CLIENTE",
    carpeta_descargas: "CARPETA DE DESCARGAS",
    regimen: "RÉGIMEN",
    // The credentials form: the FIEL this machine can prove it holds. Separate letters from
    // the settings above because it is not a setting — nothing here is written to
    // `configuracion.conf`, and the password in particular is written nowhere at all.
    credencial_rfc: "RFC DEL CONTRIBUYENTE",
    credencial_cer: "CERTIFICADO (.CER)",
    credencial_llave: "LLAVE PRIVADA (.KEY)",
    credencial_password: "CONTRASEÑA DE LA LLAVE"
  };
  var REASONS = {
    required: "OBLIGATORIO",
    too_long: "DEMASIADO LARGO",
    unknown_field: "CAMPO DESCONOCIDO",
    absolute_path: "USA SOLO UN NOMBRE DE CARPETA",
    traversal: "LA CARPETA NO PUEDE SALIR DE AQUI",
    separator: "SIN BARRAS: SOLO UN NOMBRE",
    no_values: "NO HAY NADA QUE GUARDAR",
    // A chart row's refusals (`cuenta.<rol>`), per row so the fix is where the fault is.
    unknown_role: "ROL DESCONOCIDO",
    not_text: "DEBE SER TEXTO",
    malformed_clave: "LA CLAVE NO TIENE 8 DÍGITOS",
    unknown_category: "CATEGORÍA DESCONOCIDA",
    version_missing: "FALTA LA VERSIÓN",
    storage_unavailable: "NO SE PUDO ESCRIBIR",
    // `cliente` is a choice among this installation's client folders, so a value no
    // folder answers to is refused by name instead of being stored as a hope.
    unknown_client: "NO EXISTE ESE CONTRIBUYENTE",
    // The folder the window's picker returned cannot be the data folder: each refusal is a
    // different fix, so each gets its own words.
    read_only: "LO ELIGE LA APLICACIÓN",
    not_a_directory: "NO ES UNA CARPETA",
    too_broad: "ELIGE UNA CARPETA MÁS ESPECÍFICA",
    not_writable: "NO SE PUEDE ESCRIBIR AHÍ",
    // A folder inside the installed program is deleted by the next upgrade or uninstall.
    inside_installation: "ESA CARPETA ES DEL PROGRAMA: ELIGE OTRA PARA TUS LIBROS",
    // The credentials form's refusals: one `SetupProblem` each (§7), because each is a
    // different thing to go and fix.
    invalid_rfc: "NO ES UN RFC",
    missing_certificate: "FALTA EL CERTIFICADO: ELIJA EL ARCHIVO .CER",
    missing_private_key: "FALTA LA LLAVE PRIVADA: ELIJA EL ARCHIVO .KEY",
    certificate_unreadable: "EL CERTIFICADO NO SE PUEDE LEER: ELIJA OTRO ARCHIVO .CER",
    private_key_unreadable: "LA LLAVE NO SE PUEDE LEER: ELIJA OTRO ARCHIVO .KEY",
    missing_password: "FALTA LA CONTRASEÑA DE LA LLAVE: CAPTÚRELA",
    invalid_password: "LA CONTRASEÑA NO ABRE LA LLAVE: REVÍSELA Y VUELVA A GUARDAR",
    private_key_mismatch: "LA LLAVE NO CORRESPONDE AL CERTIFICADO: ELIJA EL PAR CORRECTO",
    certificate_expired: "EL CERTIFICADO ESTÁ VENCIDO: USE UNO VIGENTE",
    certificate_not_yet_valid: "EL CERTIFICADO AÚN NO ENTRA EN VIGOR",
    rfc_mismatch: "EL CERTIFICADO ES DE OTRO RFC: USE EL DEL CONTRIBUYENTE",
    ambiguous_identity: "HAY DOS PARES DE CREDENCIALES: DEJE SOLO UNO EN LA CARPETA",
    vault_unavailable: "NO HAY LLAVERO DEL SISTEMA: NO SE GUARDÓ NADA",
    // The constancia's refusals, each with the corrective action it needs.
    csf_unreadable: "NO SE PUEDE LEER LA CONSTANCIA: ELIJA OTRO ARCHIVO",
    csf_not_a_constancia: "EL ARCHIVO NO ES UNA CONSTANCIA VÁLIDA: ELIJA EL PDF DEL SAT",
    csf_rfc_mismatch: "LA CONSTANCIA ES DE OTRO RFC: ELIJA LA DEL CONTRIBUYENTE",
    csf_import_failed: "NO SE PUDO GUARDAR LA CONSTANCIA: REVISE LOS PERMISOS DE LA CARPETA",
    csf_unavailable: "FALTA LA CONSTANCIA: ELIJA EL PDF DEL SAT",
    // Not one of the pair's problems: the disk or the application itself.
    filesystem_error: "NO SE PUDO ESCRIBIR EN LA CARPETA DE DATOS: REVISE LOS PERMISOS",
    internal_error: "ERROR INTERNO: REINTENTE; SI PERSISTE, REVISE EL REGISTRO",
    credentials_not_installed: "NO SE PUDIERON INSTALAR: SE CONSERVÓ EL PAR ANTERIOR"
  };
  var STATUS = {
    idle: "EN ESPERA",
    running: "EN CURSO",
    completed: "COMPLETADA",
    empty: "SIN DOCUMENTOS",
    failed: "FALLO"
  };
  var LEVELS = { ready: "LISTO", degraded: "DEGRADADO", failed: "FALLIDO" };
  var OUTCOMES = { running: "EN CURSO", completed: "COMPLETADA", failed: "FALLO" };

  //: The verification screen's seven probes, in Spanish. Each code is one local question
  //: the provider actually asked (``composition/providers/desktop.py``); a code this
  //: build does not ship is shown as itself rather than guessed at.
  var CHECKS = {
    // The FIEL probe is *certificate* readiness: the `.cer`, its matching `.key`, this
    // client's RFC and the validity window — public data. It never opens the key, so the row
    // says "the certificate and key are here and in force", not "the password works"; that is
    // decided when a credential is installed and when a run resolves one
    // (`composition/downloader.py:certificate_ready`).
    identity: "IDENTIDAD FIEL",
    settings: "CONFIGURACIÓN",
    storage: "ALMACENAMIENTO",
    evidence: "EVIDENCIA",
    mapping: "CATÁLOGO DE CUENTAS",
    fiscal: "FISCAL"
  };

  //: The reason codes a *view* or a *report* can carry. One table because it is one
  //: vocabulary: `view.detail` explains why a screen will not run and `report.detail`
  //: explains how a run ended, and both are the provider's own short words — never a
  //: sentence it composed for this panel (§7b keeps the words here).
  var DETAILS = {
    operation_running: "OPERACIÓN EN CURSO",
    no_taxpayer: "SIN CONTRIBUYENTE SELECCIONADO",
    ambiguous_taxpayer: "ELIGE UN CONTRIBUYENTE EN CONFIGURACIÓN",
    state_unavailable: "NO SE PUDO LEER LA INSTALACIÓN",
    // The data folder: not chosen yet, or chosen and gone. Two answers, because one is fixed
    // by picking a folder and the other by finding where it went.
    no_root_chosen: "EMPECEMOS: ELIJA LA CARPETA DE SUS CLIENTES EN CONFIGURACIÓN",
    root_unavailable: "LA CARPETA ELEGIDA YA NO EXISTE",
    storage_unavailable: "NO SE PUDO ABRIR EL ALMACENAMIENTO",
    // Processing is offered only for a taxpayer with a chart, a constancia and evidence.
    mapping_unavailable: "FALTA EL CATÁLOGO DE CUENTAS: SOLO SE NECESITA PARA PROCESAR. CRÉELO EN [A] CATÁLOGO DE CUENTAS",
    csf_unavailable: "FALTA LA CONSTANCIA DE SITUACIÓN FISCAL",
    no_evidence: "NO HAY EVIDENCIA DESCARGADA PARA ESTE CONTRIBUYENTE",
    // The folder picker's own three answers, plus the two ways a choice can land.
    directory_chosen: "CARPETA GUARDADA",
    directory_chosen_for_session: "CARPETA ELEGIDA PARA ESTA SESIÓN",
    directory_cancelled: "NO SE ELIGIÓ CARPETA",
    directory_unavailable: "ESTA VENTANA NO PUEDE ABRIR EL SELECTOR DE CARPETAS",
    // The file picker's answers, and the four ways an installation can land.
    file_chosen: "ARCHIVO ELEGIDO",
    file_cancelled: "NO SE ELIGIÓ ARCHIVO",
    file_unavailable: "ESTA VENTANA NO PUEDE ABRIR EL SELECTOR DE ARCHIVOS",
    credentials_installed: "CREDENCIALES INSTALADAS",
    credentials_unchanged: "LAS CREDENCIALES YA ESTABAN INSTALADAS",
    credentials_replaced: "CREDENCIALES REEMPLAZADAS",
    // Not a failure: the pair on disk is a different one, and a person has to say so before
    // it is overwritten. The panel draws the button that answers it.
    credentials_confirm_replace: "YA HAY OTRAS CREDENCIALES: CONFIRMA EL REEMPLAZO",
    saved_for_session: "GUARDADO PARA ESTA SESIÓN",
    identity_unavailable: "IDENTIDAD FIEL NO DISPONIBLE",
    credentials_rejected: "EL SAT RECHAZÓ LA CREDENCIAL",
    one_check_failed: "UNA COMPROBACIÓN FALLÓ",
    sat_timeout: "EL SAT NO RESPONDIÓ A TIEMPO",
    sat_request_failed: "LA SOLICITUD AL SAT FALLÓ",
    unexpected_sat_response: "RESPUESTA DEL SAT INESPERADA",
    // SAT limits identical requests. Both come back at submission and neither is a fault of
    // this client; the XML of an earlier download stays in the client's folder.
    sat_duplicate_request: "EL SAT YA TIENE ESTA SOLICITUD REGISTRADA",
    sat_lifetime_limit: "EL SAT YA NO PERMITE REPETIR ESTA SOLICITUD (LÍMITE DE POR VIDA)",
    operation_failed: "ERROR AL PROCESAR",
    // An unexpected exception: a defect, recorded with its traceback rather than classified
    // as a SAT verdict (Q-E). It carries no detail because the detail is a traceback.
    internal_error: "ERROR INTERNO",
    // The download window's refusals, each a different fix a person can make.
    missing_date_range: "ELIJA LA FECHA INICIAL Y LA FINAL",
    reversed_range: "LA FECHA INICIAL ES POSTERIOR A LA FINAL",
    future_period: "NO SE PUEDE DESCARGAR UN MES FUTURO",
    invalid_date: "FECHA INVÁLIDA",
    // A package that could not be retained or extracted: an ingestion failure, distinct
    // from any SAT verdict about the request.
    ingestion_error: "NO SE PUDO GUARDAR EL PAQUETE",
    // The taxpayer's setup, as `[C]` explains it. ``profile_missing`` is the one a person
    // meets first: onboarding happens in Configuration (§2), never as a side effect of `[P]`.
    profile_missing: "FALTA CONFIGURAR AL CONTRIBUYENTE (CARGUE SU CSF)",
    csf_profile_mismatch: "LA CONSTANCIA CAMBIÓ DESDE QUE SE CONFIGURÓ: VUÉLVALA A CARGAR",
    csf_imported: "CONSTANCIA VALIDADA: CONTRIBUYENTE CONFIGURADO",
    csf_rfc_mismatch: "LA CONSTANCIA ES DE OTRO RFC",
    csf_not_a_constancia: "EL ARCHIVO NO ES UNA CONSTANCIA LEGIBLE",
    csf_unreadable: "NO SE PUDO LEER EL ARCHIVO",
    csf_import_failed: "NO SE PUDO GUARDAR LA CONSTANCIA NI EL PERFIL",
    no_csf_chosen: "ELIJA LA CONSTANCIA (CSF)",
    csf_estado_missing: "FALTA CARGARLA",
    no_values: "NO HAY NADA QUE GUARDAR",
    // The chart of accounts, `[A]` (§10a): what each answer means for the saved file.
    chart_generated: "CATÁLOGO GENERADO: CAPTURE LOS NÚMEROS DE CUENTA",
    chart_imported: "CATÁLOGO IMPORTADO",
    catalogo_exists: "YA HAY UN CATÁLOGO: NO SE SOBRESCRIBE",
    invalid_chart: "CATÁLOGO INVÁLIDO: NO SE CAMBIÓ EL ARCHIVO GUARDADO",
    chart_unwritable: "NO SE PUDO ESCRIBIR EL CATÁLOGO: NO SE CAMBIÓ NADA",
    file_missing: "ELIJA PRIMERO EL ARCHIVO .YAML",
    mapping_incomplete: "CATÁLOGO INCOMPLETO: HAY CUENTAS SIN ASIGNAR",
    // §7's error classifications, which a download report carries as its outcome.
    ok: "COMPLETADA",
    retry: "REINTENTO",
    partition: "PARTICIÓN",
    quota_wait: "ESPERA DE CUOTA",
    duplicate: "DUPLICADO",
    not_found: "SIN DOCUMENTOS",
    authentication: "CREDENCIALES RECHAZADAS",
    fatal: "ERROR FATAL",
    unknown: "ESTADO DESCONOCIDO"
  };

  //: §7's pipeline stages and §9's DIOT conclusions: the identifiers the use cases name,
  //: in the words a person reads.
  var STAGES = {
    onboarding: "REGISTRO",
    ingestion: "INGESTA",
    fiscal: "FISCAL",
    accounting: "CONTABILIDAD",
    export: "EXPORTACIÓN",
    diot: "DIOT"
  };
  var MESSAGES = {
    file_written: "ARCHIVO GENERADO",
    no_operations: "SIN OPERACIONES",
    not_obligated: "NO OBLIGADO",
    obligation_undetermined: "OBLIGACIÓN NO DETERMINADA",
    refused: "RECHAZADO"
  };

  //: A stage's counters, named. The keys are the use cases' own (`parsed`, `packages`,
  //: `postings`); the label is the panel's.
  var COUNTS = {
    packages: "PAQUETES",
    artifacts: "ARCHIVOS",
    parsed: "PROCESADOS",
    quarantined: "EN CUARENTENA",
    failed: "CON ERROR",
    conflicted: "EN CONFLICTO",
    posted: "CONTABILIZADOS",
    proposed: "PROPUESTOS",
    skipped: "OMITIDOS",
    refused: "RECHAZADOS",
    postings: "ASIENTOS",
    sheets: "HOJAS",
    rows: "FILAS",
    findings: "HALLAZGOS",
    files: "ARCHIVOS"
  };

  //: The four transport codes (`contract.py`), in words. A code is a diagnostic, so an
  //: unknown one is shown as itself — never swallowed, never dressed as a success.
  var ERRORS = {
    UNKNOWN_METHOD: "MÉTODO NO DISPONIBLE",
    INVALID_PARAMS: "PARÁMETROS INVÁLIDOS",
    OPERATION_FAILED: "ERROR AL PROCESAR",
    BRIDGE_CLOSED: "COMUNICACIÓN CERRADA"
  };

  //: §7b's unmeasurable waits (`Activity`), as the progress line names them. The two
  //: download phases are real events the engine reports, not a timer.
  var ACTIVITIES = {
    "checking-credentials": "REVISANDO CREDENCIALES",
    "submitting-request": "ENVIANDO SOLICITUD",
    polling: "CONSULTANDO AL SAT",
    "downloading-packages": "DESCARGANDO PAQUETES",
    ingesting: "GUARDANDO LA EVIDENCIA"
  };

  //: One month × direction unit's status (`DownloadUnitOutcome.status`). ``empty`` is a
  //: completed request with nothing in the period, so it gets the explicit sentence the
  //: requirement asks for rather than looking like a failure or an empty success.
  var UNIT_STATUS = {
    ok: "OK",
    empty: "SIN CFDI EN EL PERIODO",
    failed: "FALLO",
    not_attempted: "NO INTENTADO",
    already_downloaded: "YA DESCARGADO"
  };

  //: The two sides of the ledger, in the words SAT's own catalog uses.
  var DIRECTIONS = { emitidos: "EMITIDOS", recibidos: "RECIBIDOS" };

  //: `[C]`'s five prerequisites. Codes in the port, words here (§4 #6).
  var READINESS = {
    contribuyente: "CONTRIBUYENTE SELECCIONADO",
    fiel: "FIEL CONFIGURADA",
    csf: "CSF VALIDADA",
    regimen: "RÉGIMEN FISCAL",
    catalogo: "CATÁLOGO DE CUENTAS"
  };

  var COPY = {
    loading: "CONSULTANDO...",
    choosing: "ABRIENDO EL SELECTOR DE CARPETAS...",
    picking: "ABRIENDO EL SELECTOR DE ARCHIVOS...",
    installing: "INSTALANDO CREDENCIALES...",
    importCsf: "VALIDAR E IMPORTAR CSF",
    importing: "LEYENDO LA CONSTANCIA...",
    importOk: "CONSTANCIA VALIDADA",
    importFailed: "NO SE PUDO VALIDAR LA CONSTANCIA",
    csfDetected: "CONSTANCIA DETECTADA: VALÍDELA CON EL BOTÓN",
    ready: "LISTO",
    pending: "PENDIENTE",
    notFound: "NO ENCONTRADO",
    passwordFound: "ENCONTRADA (ARCHIVO)",
    passwordKeyring: "ENCONTRADA (LLAVERO)",
    passwordMissing: "NO ENCONTRADA",
    csfValid: "VALIDADA",
    csfPendingValidation: "PENDIENTE DE VALIDACIÓN",
    csfError: "ERROR",
    nextPrefix: "SIGUIENTE:",
    allReady: "CONFIGURACIÓN COMPLETA",
    downloadReady: "LISTO PARA DESCARGAR",
    processReady: "LISTO PARA PROCESAR",
    pendingChart: "PENDIENTE: CATÁLOGO DE CUENTAS (SOLO PARA PROCESAR) → [A]",
    pendingProcess: "PENDIENTE PARA PROCESAR:",
    readiness: "ESTADO DE LA CONFIGURACIÓN",
    install: "GUARDAR CONFIGURACIÓN",
    saving: "GUARDANDO CONFIGURACIÓN...",
    saved: "CONFIGURACIÓN GUARDADA",
    savedSession: "CONFIGURACIÓN GUARDADA PARA ESTA SESIÓN",
    savedInstalled: "CONFIGURACIÓN GUARDADA Y CREDENCIALES INSTALADAS",
    saveFailed: "NO SE GUARDÓ LA CONFIGURACIÓN",
    createdNotSelected: "CREDENCIALES INSTALADAS, PERO NO SE PUDO SELECCIONAR EL CLIENTE",
    savedNotInstalled: "CONFIGURACIÓN GUARDADA, PERO LAS CREDENCIALES NO SE INSTALARON",
    createClient: "CREAR CLIENTE",
    cancelCreate: "CANCELAR",
    newClient: "NUEVO CLIENTE",
    clientSelected: "CLIENTE SELECCIONADO",
    clientCleared: "SIN CLIENTE SELECCIONADO",
    selectingClient: "CAMBIANDO DE CLIENTE...",
    installBlocked: "PARA GUARDAR LAS CREDENCIALES: ELIJA EL .CER Y EL .KEY Y CAPTURE LA CONTRASEÑA",
    credentialsInstalled: "CREDENCIALES INSTALADAS",
    installFailed: "NO SE PUDIERON INSTALAR LAS CREDENCIALES",
    credentials: "CREDENCIALES DEL SAT",
    confirmReplace: "YA HAY OTRAS CREDENCIALES INSTALADAS PARA ESTE RFC",
    replace: "REEMPLAZAR CREDENCIALES",
    show: "VER",
    hide: "OCULTAR",
    refused: "NO DISPONIBLE",
    running: "OPERACIÓN EN CURSO",
    noPeriods: "SIN PERIODOS",
    unselected: "SELECCIONAR CARPETA",
    noRuns: "SIN EJECUCIONES EN ESTA SESIÓN",
    noChecks: "SIN COMPROBACIONES",
    downloads: "PAQUETES",
    documents: "DOCUMENTOS",
    xmls: "XML",
    startDate: "FECHA INICIAL",
    endDate: "FECHA FINAL",
    period: "PERIODO",
    direction: "DIRECCIÓN",
    phase: "FASE",
    unit: "UNIDAD",
    generatedNow: "GENERADO EN ESTA EJECUCIÓN",
    generatedBefore: "DE UNA EJECUCIÓN ANTERIOR",
    missingFile: "ARCHIVO YA NO ESTÁ",
    nothing: "\u2014",
    accountsNone: "SIN CAT\u00c1LOGO",
    accountsDraft: "BORRADOR",
    accountsComplete: "COMPLETO",
    accountsUnassigned: "SIN ASIGNAR",
    accountsOf: "CUENTAS SIN ASIGNAR:",
    generate: "GENERAR",
    saveChart: "GUARDAR",
    importChart: "IMPORTAR\u2026",
    back: "VOLVER",
    chartFooter: "TAB \u00b7 SIGUIENTE CAMPO    ESC \u00b7 MEN\u00da"
  };

  //: The configuration screen's confirmation, by what the store actually did — `saved`
  //: only when a file holds the value, `saved_for_session` when the window is all that does.
  var SAVED = {
    saved: "GUARDADO",
    saved_for_session: "GUARDADO PARA ESTA SESIÓN"
  };

  //: The two report kinds M4/M5 name, as the history detail labels them.
  var EXPORT_KINDS = { xlsx: "EXCEL", diot: "DIOT" };

  var panel = document.getElementById("screen");
  var titleNode = document.getElementById("screen-title");
  var hintNode = document.getElementById("screen-hint");
  var bodyNode = document.getElementById("screen-body");
  var footNode = document.getElementById("screen-foot");
  var surface = document.getElementById("design-surface");
  //: The one keycap whose promise changes with the layer: `Enter` selects at the menu
  //: and runs inside a screen. `Esc` and the arrows read the same everywhere.
  var actCap = document.querySelector(".cap-label.l2");

  //: The open screen, or `null`. Everything the panel draws is read from here.
  var current = null;
  var timer = null; //: the poll that is waiting
  var sequence = 0; //: invalidates a poll armed for a screen that has since closed

  // --- small DOM helpers ----------------------------------------------------

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function line(tag, name, value, selected) {
    var row = el("div", "screen-line" + (selected ? " is-selected" : ""));
    row.appendChild(el("span", "tag", tag || ""));
    row.appendChild(el("span", "name", name));
    row.appendChild(el("span", "value", value));
    return row;
  }

  function note(text) {
    return el("div", "screen-note", text);
  }

  function rule() {
    return el("div", "screen-rule");
  }

  function pad2(value) {
    return value < 10 ? "0" + value : String(value);
  }

  //: `{year, month}` as the panel writes it. A period this build cannot name is refused
  //: rather than printed as `undefined`.
  function periodText(period) {
    if (!period || typeof period.year !== "number" || typeof period.month !== "number") {
      return COPY.nothing;
    }
    var month = MESES[period.month - 1];
    return (month || COPY.nothing) + " " + period.year;
  }

  //: A unit's month, which the application reports as `YYYY-MM` (the CLI's own label),
  //: written the way this panel writes every other month. A value this build cannot parse
  //: is shown verbatim rather than guessed at.
  function unitPeriodText(value) {
    if (typeof value !== "string") return COPY.nothing;
    var match = /^(\d{4})-(\d{2})$/.exec(value);
    if (!match) return value;
    var month = MESES[parseInt(match[2], 10) - 1];
    return (month || COPY.nothing) + " " + match[1];
  }

  function directionText(code) {
    return Object.prototype.hasOwnProperty.call(DIRECTIONS, code)
      ? DIRECTIONS[code]
      : String(code || COPY.nothing).toUpperCase();
  }

  function unitStatusText(code) {
    return Object.prototype.hasOwnProperty.call(UNIT_STATUS, code)
      ? UNIT_STATUS[code]
      : String(code || COPY.nothing).toUpperCase();
  }

  //: The first and last calendar day of a suggested month, as the `YYYY-MM-DD` a native
  //: date input carries. Choosing a suggestion is a *convenience*: it fills the two date
  //: fields, which are the only thing the run reads. Computed arithmetically because this
  //: module may not construct a `Date` — one module owns the clock (B8).
  function monthBounds(period) {
    if (!period || typeof period.year !== "number" || typeof period.month !== "number") {
      return null;
    }
    return {
      desde: period.year + "-" + pad2(period.month) + "-01",
      hasta: period.year + "-" + pad2(period.month) + "-" + pad2(daysInMonth(period.year, period.month))
    };
  }

  function daysInMonth(year, month) {
    if (month === 2) {
      var leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
      return leap ? 29 : 28;
    }
    return [4, 6, 9, 11].indexOf(month) >= 0 ? 30 : 31;
  }

  function countText(value) {
    return typeof value === "number" ? String(value) : COPY.nothing;
  }

  function statusText(code) {
    return Object.prototype.hasOwnProperty.call(STATUS, code) ? STATUS[code] : COPY.nothing;
  }

  function outcomeText(code) {
    return Object.prototype.hasOwnProperty.call(OUTCOMES, code) ? OUTCOMES[code] : COPY.nothing;
  }

  function levelText(code) {
    return Object.prototype.hasOwnProperty.call(LEVELS, code) ? LEVELS[code] : COPY.nothing;
  }

  function reasonText(code) {
    return Object.prototype.hasOwnProperty.call(REASONS, code) ? REASONS[code] : String(code);
  }

  function fieldName(code) {
    return Object.prototype.hasOwnProperty.call(FIELD_NAMES, code) ? FIELD_NAMES[code] : String(code).toUpperCase();
  }

  //: A code from a closed table. The fallbacks differ on purpose: a stage or a check is a
  //: *label* the panel must show, so an unknown one is written as itself; a reason or a
  //: sentence is something the panel may not invent, so an unknown one yields `null` and
  //: the caller falls back to its own Spanish wording.
  function codeText(table, code) {
    return Object.prototype.hasOwnProperty.call(table, code) ? table[code] : null;
  }

  function checkText(code) {
    if (codeText(CHECKS, code) !== null) return CHECKS[code];
    // `{probe}_unavailable` is the provider's own shape for a failed probe.
    var suffix = "_unavailable";
    if (typeof code === "string" && code.length > suffix.length &&
        code.slice(-suffix.length) === suffix) {
      var name = codeText(CHECKS, code.slice(0, -suffix.length));
      if (name !== null) return name + " NO DISPONIBLE";
    }
    return String(code).toUpperCase();
  }

  function detailText(code) {
    if (typeof code !== "string") return null;
    // A download refused for its FIEL answers with the credential's own code
    // (`missing_password`, `rfc_mismatch`…): the same sentence Configuration draws for it,
    // so the person is told what to fix instead of reading a raw identifier.
    var own = codeText(DETAILS, code);
    return own !== null ? own : codeText(REASONS, code);
  }

  function stageText(code) {
    var name = codeText(STAGES, code);
    return name !== null ? name : String(code).toUpperCase();
  }

  function messageText(code) {
    return typeof code === "string" ? codeText(MESSAGES, code) : null;
  }

  function activityText(code) {
    var name = codeText(ACTIVITIES, code);
    return name !== null ? name : String(code).toUpperCase();
  }

  //: What the store did with a save, in words: the detail the provider answered with, or
  //: the session wording when a build answers nothing this table knows.
  function savedText(code) {
    var name = codeText(SAVED, code);
    return name !== null ? name : SAVED.saved_for_session;
  }

  //: A record's taxpayer and instants. A field the provider did not send reads as the dash,
  //: never as `undefined`: an older record is a record without that fact, not a broken one.
  function rfcText(record) {
    return record && record.client_rfc ? String(record.client_rfc) : COPY.nothing;
  }

  function whenText(value) {
    if (!value) return COPY.nothing;
    var text = String(value).replace("T", " ");
    return text.length >= 16 ? text.slice(0, 16) : text;
  }

  //: One report: what it is, which file, and whether this run wrote it — and whether the
  //: file is still there. The three answers are different facts and are never collapsed.
  function exportText(entry) {
    var kind = EXPORT_KINDS[entry.kind] || String(entry.kind || "").toUpperCase();
    var state;
    if (entry.present !== true) state = COPY.missingFile;
    else if (entry.generated_by_this_run === true) state = COPY.generatedNow;
    else state = COPY.generatedBefore;
    return kind + " · " + String(entry.file_name || COPY.nothing) + " · " + state;
  }

  function countLabel(code) {
    var name = codeText(COUNTS, code);
    return name !== null ? name : String(code).toUpperCase();
  }

  function errorText(code) {
    var name = codeText(ERRORS, code);
    return name !== null ? name : String(code);
  }

  //: The panel's own state, in the DOM: what the specs and the pixel probes read.
  function publish(state) {
    if (!panel) return;
    panel.setAttribute("data-screen", current ? current.screen : "");
    panel.setAttribute("data-screen-state", state || "");
  }

  // --- opening and closing --------------------------------------------------

  function paintCaps(opened) {
    // The footer keycaps promise what the keys do: inside a screen `Enter` runs the
    // screen's one action, at the menu it selects. `Esc` keeps its single word — it
    // dismisses the topmost layer, here and everywhere — so it is not repainted.
    if (actCap) actCap.textContent = opened ? "Ejecutar" : "Seleccionar";
  }

  function stopPolling() {
    sequence += 1;
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  }

  function show(name) {
    stopPolling();
    current = {
      screen: name,
      view: null,
      index: 0,
      period: null,
      detail: null,
      errors: [],
      // The credentials form's two extra facts: what the last action said, and whether the
      // provider is waiting for a person to confirm replacing a different pair.
      confirmReplace: false,
      running: false,
      activity: null,
      completed: null,
      total: null,
      report: null,
      // The download screen's two date fields (`YYYY-MM-DD`, a native date input) and the
      // unit the application reports it is currently executing. The dates are what the run
      // sends; the suggestion list only fills them.
      desde: "",
      hasta: "",
      progressPeriod: null,
      progressDirection: null,
      phase: null
    };
    if (panel) {
      panel.classList.add("is-open");
      panel.setAttribute("aria-hidden", "false");
    }
    if (titleNode) titleNode.textContent = TITLES[name] || "";
    if (hintNode) hintNode.textContent = "";
    if (bodyNode) {
      clear(bodyNode);
      bodyNode.appendChild(note(COPY.loading));
    }
    if (footNode) footNode.textContent = "";
    paintCaps(true);
    publish("loading");
    return query();
  }

  function close() {
    stopPolling();
    current = null;
    if (panel) {
      panel.classList.remove("is-open");
      panel.setAttribute("aria-hidden", "true");
    }
    [bodyNode, titleNode, hintNode, footNode].forEach(function (node) {
      if (node) clear(node);
    });
    paintCaps(false);
    publish("");
    if (surface && typeof surface.focus === "function") surface.focus();
    return true;
  }

  function isOpen() {
    return current !== null;
  }

  // --- reading --------------------------------------------------------------

  function query() {
    if (!current) return Promise.resolve(null);
    var screen = current.screen;
    var params = { screen: screen };
    var record = current.detail;
    if (screen === "history" && record) params.record = record;
    if (current.period && ACTIONS[screen]) params.period = current.period;
    return bridge.invoke("screen_query", params).then(
      function (view) {
        if (!current || current.screen !== screen) return null;
        current.view = view;
        draw("ready");
        reconnect(screen);
        return view;
      },
      function (error) {
        failed(error, "query");
        return null;
      }
    );
  }

  //: An operation outlives its panel: leaving [D] and coming back must show the run that is
  //: still in flight, not "EN ESPERA". Asked once when the panel opens; a snapshot that is
  //: not running, or a channel that cannot answer, leaves the panel exactly as it was drawn.
  function reconnect(screen) {
    if (!current || current.running || (screen !== "download" && screen !== "process")) return;
    var mine = sequence;
    bridge.invoke("get_progress", {}).then(
      function (snapshot) {
        if (!current || sequence !== mine || current.screen !== screen || current.running) return;
        if (!snapshot || snapshot.running !== true) return;
        current.running = true;
        current.report = null;
        current.activity = snapshot.activity || null;
        current.progressPeriod = snapshot.period || null;
        current.progressDirection = snapshot.direction || null;
        current.phase = snapshot.phase || null;
        current.waitedSeconds =
          typeof snapshot.waited_seconds === "number" ? snapshot.waited_seconds : null;
        current.completed = typeof snapshot.completed === "number" ? snapshot.completed : null;
        current.total = typeof snapshot.total === "number" ? snapshot.total : null;
        draw("running");
        poll();
      },
      function () {}
    );
  }

  function failed(error, phase) {
    var code = (error && error.code) || "OPERATION_FAILED";
    if (phase === "query" && code === "UNKNOWN_METHOD") {
      // This launch has no screens behind it (a static snapshot, or a test double that
      // only answers the app state). Back to the menu and say so once, rather than
      // leaving an empty panel that looks like an empty answer.
      close();
      if (render) render.notice(COPY.refused);
      return;
    }
    if (!current) return;
    current.view = null;
    current.running = false;
    stopPolling();
    draw("error", code);
    // The header carries the same verdict as the panel. Without this it kept whatever the
    // request announced before it left ("INSTALANDO…", "LEYENDO LA CONSTANCIA…"), so a
    // person saw a loading sentence for an operation that had already ended.
    if (render) render.notice(errorText(code));
  }

  function draw(state, code) {
    if (!current || !bodyNode) return;
    clear(bodyNode);
    if (state === "error") {
      bodyNode.appendChild(note("ERROR: " + errorText(code)));
      if (footNode) footNode.textContent = "ESC · VOLVER";
      publish("error");
      return;
    }
    var view = current.view || {};
    if (current.screen === "download" || current.screen === "process") drawPeriods(view);
    else if (current.screen === "history") drawHistory(view);
    else if (current.screen === "verify") drawVerify(view);
    else if (current.screen === "accounts") drawAccounts(view);
    else drawConfiguration(view);
    publish(state);
  }

  // --- configuration: four sections, one status per component -----------------

  //: `[C]` as the accountant reads it: CONTRIBUYENTE · IDENTIDAD FISCAL · CONSTANCIA ·
  //: CATÁLOGO. Every status comes from what the provider reported — a file being present
  //: never paints a ✓ by itself — and the password box exists only when no supported
  //: password source was found.
  function drawConfiguration(view) {
    var fields = {};
    (Array.isArray(view.fields) ? view.fields : []).forEach(function (f) { fields[f.field] = f; });
    var readiness = {};
    (Array.isArray(view.readiness) ? view.readiness : []).forEach(function (i) { readiness[i.item] = i; });
    var hints = Array.isArray(view.hints) ? view.hints : [];
    var hasFile = hints.indexOf("password_source_file") >= 0;
    var hasKeyring = hints.indexOf("password_source_keyring") >= 0;
    if (!current.draft) current.draft = {};

    function value(name) { return fields[name] ? String(fields[name].value || "") : ""; }
    function st(item) {
      var r = readiness[item];
      if (!r) return COPY.nothing;
      if (r.ready) return COPY.ready;
      var said = detailText(r.detail);
      return said === null ? COPY.pending : said;
    }
    function mark(ok) { return ok ? "\u2713" : "\u25CB"; }
    function row(name) {
      var f = fields[name];
      if (!f) return null;
      var node = el("div", "screen-form-row");
      node.appendChild(el("span", "name", fieldName(name)));
      var input = fieldElement(f);
      input.setAttribute("data-field", name);
      if (name === "cliente") {
        // The selection is not a draft: it is the application's state, saved the moment it
        // changes, and the previous taxpayer's view is cleared before the next one is read.
        input.value = f.value || "";
        input.addEventListener("change", function () { selectClient(input.value); });
      } else {
        input.value = current.draft[name] !== undefined ? current.draft[name] : f.value || "";
        input.addEventListener("input", function () { current.draft[name] = input.value; });
      }
      input.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          event.preventDefault();
          back();
        } else if (event.key === "Enter") {
          // Enter never saves: the only write on this screen is `GUARDAR CONFIGURACIÓN`.
          event.preventDefault();
          event.stopPropagation();
        }
      });
      node.appendChild(input);
      if (f.secret === true) node.appendChild(secretToggle(input));
      if (f.action) node.appendChild(pickButton(f));
      var error = errorFor(name);
      if (error) node.appendChild(el("span", "name", error));
      return node;
    }
    function add(node) { if (node) bodyNode.appendChild(node); }

    bodyNode.appendChild(note("CONTRIBUYENTE"));
    add(row("carpeta_datos"));
    add(row("cliente"));
    var creating = current.creating === true;
    if (!value("cliente")) {
      // Nobody is selected: the data folder and the taxpayer choice are all there is. No
      // identity, constancia or catalogue is drawn for a taxpayer that does not exist; the
      // registration form appears only after `CREAR CLIENTE`.
      if (!creating) {
        bodyNode.appendChild(createClientButton(value("carpeta_datos") !== ""));
        if (footNode) footNode.textContent = "TAB · CAMPO    ESC · VOLVER";
        paintFocus();
        focusField(current.index);
        return;
      }
      bodyNode.appendChild(rule());
      bodyNode.appendChild(note(COPY.newClient));
      add(row("credencial_rfc"));
      bodyNode.appendChild(line(value("credencial_cer") ? "✓" : "○", "CERTIFICADO", value("credencial_cer") || COPY.notFound));
      bodyNode.appendChild(line(value("credencial_llave") ? "✓" : "○", "LLAVE PRIVADA", value("credencial_llave") || COPY.notFound));
      add(row("credencial_cer"));
      add(row("credencial_llave"));
      add(row("credencial_password"));
      bodyNode.appendChild(installButton());
      if (!canInstall()) bodyNode.appendChild(note(COPY.installBlocked));
      bodyNode.appendChild(cancelCreateButton());
      if (footNode) footNode.textContent = "TAB · CAMPO    ESC · VOLVER";
      paintFocus();
      focusField(current.index);
      return;
    }
    add(row("carpeta_descargas"));
    bodyNode.appendChild(rule());

    bodyNode.appendChild(note("IDENTIDAD FISCAL (FIEL)"));
    bodyNode.appendChild(line(value("credencial_cer") ? "\u2713" : "\u25CB", "CERTIFICADO", value("credencial_cer") || COPY.notFound));
    bodyNode.appendChild(line(value("credencial_llave") ? "\u2713" : "\u25CB", "LLAVE PRIVADA", value("credencial_llave") || COPY.notFound));
    bodyNode.appendChild(line(hasFile || hasKeyring ? "\u2713" : "\u25CB", "CONTRASEÑA", hasFile ? COPY.passwordFound : hasKeyring ? COPY.passwordKeyring : COPY.passwordMissing));
    bodyNode.appendChild(line(mark(readiness.fiel && readiness.fiel.ready), "IDENTIDAD", st("fiel")));
    add(row("credencial_cer"));
    add(row("credencial_llave"));
    if (!(hasFile || hasKeyring)) add(row("credencial_password"));
    if (current.confirmReplace) {
      bodyNode.appendChild(note(COPY.confirmReplace));
      bodyNode.appendChild(confirmButton());
    }
    bodyNode.appendChild(installButton());
    if (!canInstall()) bodyNode.appendChild(note(COPY.installBlocked));
    bodyNode.appendChild(rule());

    bodyNode.appendChild(note("CONSTANCIA DE SITUACIÓN FISCAL"));
    // The constancia travels as *facts* (), never as fields: no internal field
    // name can be printed and no input is drawn for them.
    var csfFacts = view.csf || {};
    var csfName = csfFacts.documento || "";
    var csfState = csfFacts.estado || "";
    bodyNode.appendChild(line(csfName ? "\u2713" : "\u25CB", "DOCUMENTO", csfName || COPY.notFound));
    bodyNode.appendChild(line(csfState === "valid" ? "\u2713" : "\u25CB", "ESTADO", csfState === "valid" ? COPY.csfValid : csfState === "missing" ? COPY.csfPendingValidation : (detailText(csfState) || COPY.csfError)));
    // The extracted facts, as information — never as form fields: no internal field name is
    // printed, no input box appears, and nothing is repeated elsewhere on the screen.
    function fact(label, name) {
      bodyNode.appendChild(line("", label, value(name) || COPY.nothing));
    }
    function factText(label, text) {
      bodyNode.appendChild(line("", label, text || COPY.nothing));
    }
    factText("RAZÓN SOCIAL", csfFacts.razon_social);
    factText("PERSONA", csfFacts.persona);
    factText("RÉGIMEN FISCAL", csfFacts.regimen);
    factText("OBLIGACIONES", csfFacts.obligaciones);
    // Validation is automatic, so there is no validate button, and no picker while a file is
    // already detected: the only reason to show `ELEGIR CSF` is that nothing was found — or
    // that validation failed and another document must be chosen.
    if (!csfName || (csfState !== "valid" && csfState !== "pending")) {
      var csfRow = el("div", "screen-form-row");
      csfRow.appendChild(pickButton({ action: "csf", field: "csf_archivo" }));
      bodyNode.appendChild(csfRow);
    }
    bodyNode.appendChild(rule());

    bodyNode.appendChild(note("CATÁLOGO CONTABLE"));
    bodyNode.appendChild(line(mark(readiness.catalogo && readiness.catalogo.ready), "CATÁLOGO", st("catalogo")));

    drawOperationStatus(view);
    if (footNode) footNode.textContent = "TAB · CAMPO    ESC · VOLVER";
    paintFocus();
    focusField(current.index);
  }

  //: Readiness is per operation. Downloading needs the taxpayer and a valid FIEL; processing
  //: also needs the CSF, the régimen and the chart of accounts. A missing chart is therefore
  //: a *processing* note, never a reason to call the whole configuration incomplete.
  var DOWNLOAD_ITEMS = ["contribuyente", "fiel"];

  function drawOperationStatus(view) {
    var items = Array.isArray(view.readiness) ? view.readiness : [];
    var blocking = items.filter(function (i) {
      return DOWNLOAD_ITEMS.indexOf(i.item) >= 0 && !i.ready;
    });
    if (blocking.length) {
      bodyNode.appendChild(note(COPY.nextPrefix + " " + readinessLabel(blocking[0])));
      return;
    }
    bodyNode.appendChild(note(COPY.downloadReady));
    var rest = items.filter(function (i) {
      return DOWNLOAD_ITEMS.indexOf(i.item) < 0 && !i.ready;
    });
    if (!rest.length) {
      bodyNode.appendChild(note(COPY.processReady));
      return;
    }
    var chartOnly = rest.length === 1 && rest[0].item === "catalogo";
    bodyNode.appendChild(
      note(chartOnly ? COPY.pendingChart : COPY.pendingProcess + " " + readinessLabel(rest[0]))
    );
  }

  function readinessLabel(item) {
    var label = Object.prototype.hasOwnProperty.call(READINESS, item.item) ? READINESS[item.item] : String(item.item).toUpperCase();
    var said = detailText(item.detail);
    return said === null ? label : label + " (" + said + ")";
  }

  // --- the period screens (download / process) ------------------------------

  function drawPeriods(view) {
    // The download screen asks for an inclusive date range with two native date inputs;
    // the offered months below are a convenience that fills them, never an authorisation.
    // The process screen still works in single months, so it draws no date fields.
    if (current.screen === "download") drawDateWindow();
    var periods = Array.isArray(view.periods) ? view.periods : [];
    if (!periods.length) bodyNode.appendChild(note(COPY.noPeriods));
    periods.forEach(function (period, index) {
      var selected = index === current.index;
      var row = line("[" + (index + 1) + "]", periodText(period), selected ? "\u25B6" : "", selected);
      row.setAttribute("data-period", String(index));
      row.setAttribute("data-selected", selected ? "true" : "false");
      row.addEventListener("click", function () {
        choose(index);
      });
      bodyNode.appendChild(row);
    });
    if (!current.period && periods.length) current.period = periods[current.index] || periods[0];
    bodyNode.appendChild(rule());
    if (view.available !== true) {
      // The provider's own answer: an unavailable screen is not a hidden one. Its reason
      // is a code, so the sentence is the panel's — and a code this build does not know
      // says "no disponible" rather than echoing an identifier at a person.
      var why = detailText(view.detail);
      bodyNode.appendChild(note(why === null ? COPY.refused : COPY.refused + ": " + why));
    }
    drawOperation();
  }

  //: The two required dates, as native date inputs. Empty on first render on purpose: a
  //: prefilled date would be a default the requirement forbids, and the run must send
  //: exactly what a person chose.
  function drawDateWindow() {
    bodyNode.appendChild(dateRow(COPY.startDate, "desde"));
    bodyNode.appendChild(dateRow(COPY.endDate, "hasta"));
    bodyNode.appendChild(rule());
  }

  function dateRow(label, field) {
    var row = el("div", "screen-form-row");
    row.appendChild(el("span", "name", label));
    var input = el("input", "screen-input");
    input.type = "date";
    input.setAttribute("data-field", field);
    input.value = current[field] || "";
    var remember = function () {
      current[field] = input.value;
    };
    input.addEventListener("input", remember);
    input.addEventListener("change", remember);
    // While a date field has focus the global handler lets the field answer; these two
    // keys are the screen's own — Enter runs the download, Esc goes back.
    input.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        run();
      } else if (event.key === "Escape") {
        event.preventDefault();
        back();
      }
    });
    row.appendChild(input);
    return row;
  }

  function drawOperation() {
    if (!bodyNode) return;
    if (current.running) {
      bodyNode.appendChild(line("", "ESTADO", COPY.running));
      // The unit and phase come from the operation channel (real execution events), so a
      // person can see *which* month/direction is in flight and what it is doing.
      if (current.progressPeriod) {
        bodyNode.appendChild(line("", COPY.period, unitPeriodText(current.progressPeriod)));
      }
      if (current.progressDirection) {
        bodyNode.appendChild(line("", COPY.direction, directionText(current.progressDirection)));
      }
      if (current.phase) bodyNode.appendChild(line("", COPY.phase, activityText(current.phase)));
      if (typeof current.completed === "number" && typeof current.total === "number") {
        bodyNode.appendChild(line("", "AVANCE", current.completed + " DE " + current.total));
      }
      // The SAT can take a long time to prepare a package; the wait is bounded, and saying so
      // keeps a slow request from looking like a hang.
      if (typeof current.waitedSeconds === "number") {
        bodyNode.appendChild(
          line("", "TIEMPO ESPERADO", Math.floor(current.waitedSeconds / 60) + " MIN DE 60")
        );
      }
      bodyNode.appendChild(line("", "LÍMITE DE ESPERA", "1 HORA POR SOLICITUD"));
      if (footNode) footNode.textContent = "ESPERANDO AL MOTOR";
      return;
    }
    var report = current.report;
    if (!report) {
      bodyNode.appendChild(line("", "ESTADO", STATUS.idle));
      if (footNode) footNode.textContent = "ENTER · EJECUTAR    ESC · VOLVER";
      return;
    }
    var state = report.status
      ? statusText(report.status)
      : report.accepted
        ? "TERMINADA"
        : STATUS.failed;
    bodyNode.appendChild(line("", "ESTADO", state));
    if (current.screen === "download") {
      bodyNode.appendChild(line("", COPY.downloads, countText(report.packages)));
      bodyNode.appendChild(line("", COPY.xmls, countText(report.xmls)));
    } else {
      bodyNode.appendChild(line("", COPY.documents, countText(report.documents)));
    }
    if (current.screen === "download") drawUnits(report);
    if (report.failed_stage) {
      bodyNode.appendChild(line("", "ETAPA FALLIDA", stageText(report.failed_stage)));
    }
    if (Array.isArray(report.stages) && report.stages.length) {
      bodyNode.appendChild(rule());
      report.stages.forEach(function (stage) {
        bodyNode.appendChild(line("", stageText(stage.stage), countsText(stage.counts)));
        var said = messageText(stage.message);
        if (said !== null) bodyNode.appendChild(note(said));
      });
    }
    if (Array.isArray(report.outputs) && report.outputs.length) {
      bodyNode.appendChild(rule());
      report.outputs.forEach(function (name) {
        bodyNode.appendChild(line("", "ARCHIVO", String(name)));
      });
    }
    var detail = detailText(report.detail);
    if (detail !== null) bodyNode.appendChild(note(detail));
    if (footNode) footNode.textContent = "ENTER · EJECUTAR    ESC · VOLVER";
  }

  //: One row per month × direction, in execution order. A unit's counts are its own, so a
  //: later failure can never hide what an earlier unit retained.
  function drawUnits(report) {
    if (!Array.isArray(report.units) || !report.units.length) return;
    bodyNode.appendChild(rule());
    report.units.forEach(function (unit) {
      bodyNode.appendChild(unitRow(unit));
      var said = unitNote(unit);
      if (said !== null) bodyNode.appendChild(note(said));
    });
  }

  function unitRow(unit) {
    var name = unitPeriodText(unit.period) + " \u00B7 " + directionText(unit.direction);
    var value = unitStatusText(unit.status);
    if (unit.status === "ok") {
      value =
        value +
        "  " +
        COPY.downloads +
        "=" +
        countText(unit.packages) +
        "  " +
        COPY.xmls +
        "=" +
        countText(unit.xmls);
    }
    var row = line(unitSymbol(unit.status), name, value);
    row.setAttribute("data-unit", String(unit.period) + ":" + String(unit.direction));
    row.setAttribute("data-unit-status", String(unit.status));
    if (unit.status === "failed" || unit.status === "not_attempted") row.classList.add("is-quiet");
    return row;
  }

  function unitSymbol(status) {
    if (status === "ok") return "\u2713";
    if (status === "empty") return "\u25CB";
    if (status === "already_downloaded") return "\u2713";
    if (status === "failed") return "\u2717";
    return "\u2014";
  }

  //: A failed unit's own explanation: the kind of failure, plus SAT's code, message and
  //: request state when it supplied them. Never a secret — these are the same non-secret
  //: fields the domain's typed errors carry.
  function unitNote(unit) {
    var parts = [];
    var kind = detailText(unit.error) || detailText(unit.detail);
    if (kind !== null) parts.push(kind);
    if (unit.code) parts.push("SAT " + String(unit.code));
    if (unit.request_state) parts.push("ESTADO " + String(unit.request_state));
    if (unit.message) parts.push(String(unit.message));
    return parts.length ? parts.join(" \u00B7 ") : null;
  }

  //: A stage's counters, in the order the stage wrote them: `PAQUETES=1  ARCHIVOS=2`.
  function countsText(counts) {
    if (!counts || typeof counts !== "object") return COPY.nothing;
    return Object.keys(counts)
      .map(function (key) {
        return countLabel(key) + "=" + counts[key];
      })
      .join("  ");
  }

  // --- process history ------------------------------------------------------

  function drawHistory(view) {
    var records = Array.isArray(view.records) ? view.records : [];
    if (current.detail) {
      drawRecord(view.record || null);
      return;
    }
    if (!records.length) {
      // Two different emptinesses: a taxpayer with no runs yet, and a launch with no
      // taxpayer to list for. The provider's code says which; the panel owns the words, and
      // a code this build does not know falls back to the plain sentence.
      bodyNode.appendChild(note(detailText(view.detail) || COPY.noRuns));
    }
    records.forEach(function (record, index) {
      var selected = index === current.index;
      var row = line(
        "[" + (index + 1) + "]",
        rfcText(record) + " · " + periodText(record.period),
        outcomeText(record.outcome) + " · " + countText(record.documents) + " " + COPY.documents,
        selected
      );
      row.setAttribute("data-run", String(record.run_id));
      row.setAttribute("data-selected", selected ? "true" : "false");
      row.addEventListener("click", function () {
        choose(index);
        openRecord();
      });
      bodyNode.appendChild(row);
    });
    bodyNode.appendChild(rule());
    bodyNode.appendChild(note("HISTORIAL DE PROCESOS"));
    if (footNode) footNode.textContent = "ENTER · ABRIR    ESC · VOLVER";
  }

  function drawRecord(record) {
    if (!record) {
      bodyNode.appendChild(note(COPY.noRuns));
      return;
    }
    bodyNode.appendChild(line("", "PROCESO", String(record.run_id)));
    bodyNode.appendChild(line("", "CONTRIBUYENTE", rfcText(record)));
    bodyNode.appendChild(line("", "PERIODO", periodText(record.period)));
    bodyNode.appendChild(line("", "ESTADO", outcomeText(record.outcome)));
    bodyNode.appendChild(line("", "INICIO", whenText(record.started_at)));
    bodyNode.appendChild(line("", "FIN", whenText(record.finished_at)));
    bodyNode.appendChild(line("", COPY.documents, countText(record.documents)));
    bodyNode.appendChild(line("", COPY.downloads, countText(record.packages)));
    // The reports the period has, and whether this run is the one that wrote them. A run
    // that only inherited a file lists it as such rather than claiming the work.
    var exports = Array.isArray(record.exports) ? record.exports : [];
    if (exports.length) {
      bodyNode.appendChild(rule());
      bodyNode.appendChild(note("ARCHIVOS DEL PERIODO"));
      exports.forEach(function (entry) {
        bodyNode.appendChild(note(exportText(entry)));
      });
    }
    var why = detailText(record.detail);
    if (why !== null) bodyNode.appendChild(note(why));
    if (footNode) footNode.textContent = "ESC · VOLVER A LA LISTA";
  }

  // --- verification ---------------------------------------------------------

  function drawVerify(view) {
    var checks = Array.isArray(view.checks) ? view.checks : [];
    bodyNode.appendChild(line("", "NIVEL", levelText(view.level)));
    bodyNode.appendChild(rule());
    if (!checks.length) bodyNode.appendChild(note(COPY.noChecks));
    checks.forEach(function (check) {
      var row = line(
        check.ok ? "\u2713" : "\u2717",
        checkText(check.check),
        check.ok ? "OK" : checkDetail(check)
      );
      row.setAttribute("data-check", String(check.check));
      row.setAttribute("data-ok", check.ok ? "true" : "false");
      if (!check.ok) row.classList.add("is-quiet");
      bodyNode.appendChild(row);
    });
    var why = detailText(view.detail);
    if (why !== null) bodyNode.appendChild(note(why));
    if (footNode) footNode.textContent = "ENTER · REVISAR DE NUEVO    ESC · VOLVER";
  }

  //: What a failed probe's own detail says, in Spanish; a probe that gave no reason gets
  //: the panel's word rather than an empty cell.
  function checkDetail(check) {
    // A failed probe carries `{probe}_unavailable`. The panel's own table wins when it names
    // the code (so a row can say "IDENTIDAD FIEL NO DISPONIBLE" rather than a generic suffix),
    // and the probe's label is the fallback for a code this build does not ship.
    if (typeof check.detail === "string" && check.detail) {
      var said = detailText(check.detail);
      return said !== null ? said : checkText(check.detail);
    }
    return STATUS.failed;
  }

  // --- the chart of accounts, [A] (§10a) ------------------------------------

  //: The account a row shows: what the person typed if they typed, else what is saved.
  function chartValue(row) {
    var typed = current.chart && current.chart[row.role];
    return typeof typed === "string" ? typed : row.account || "";
  }

  //: Roles still blank, counting what is typed *now*: the count is live, the file is not.
  function unassignedNow(rows) {
    return rows.filter(function (row) { return !chartValue(row).trim(); }).length;
  }

  function chartRowError(role) {
    var errors = current.errors || [];
    for (var i = 0; i < errors.length; i += 1) {
      if (errors[i].field === "cuenta." + role) return reasonText(errors[i].reason);
    }
    return null;
  }

  function chartStatusText(view) {
    var version = view.mapping_version ? " v" + view.mapping_version : "";
    if (view.status === "completo") return COPY.accountsComplete + version;
    if (view.status === "borrador") return COPY.accountsDraft + version;
    return COPY.accountsNone;
  }

  //: A button drives the screen (no bare letter is reserved): a click, or Enter/Space on
  //: the focused button, both of which the browser maps to `click`.
  function chartButton(label, name) {
    var button = el("button", "screen-button", label);
    button.type = "button";
    button.setAttribute("data-chart-action", name);
    button.addEventListener("click", function (event) {
      event.preventDefault();
      chartAct(name);
    });
    return button;
  }

  function drawAccounts(view) {
    if (!current.chart) current.chart = {};
    var rows = Array.isArray(view.rows) ? view.rows : [];
    bodyNode.appendChild(line("", "ESTADO", chartStatusText(view)));
    var count = line("", COPY.accountsOf, String(unassignedNow(rows)));
    count.setAttribute("data-unassigned", "true");
    if (view.status !== "sin_catalogo") bodyNode.appendChild(count);
    bodyNode.appendChild(rule());
    var said = current.chartDetail !== undefined && current.chartDetail !== null;
    var why = detailText(said ? current.chartDetail : view.detail);
    if (why !== null) bodyNode.appendChild(note(why));
    (current.errors || []).forEach(function (error) {
      if (error.field === "catalogo" || error.field === "mapping_version") {
        bodyNode.appendChild(note(reasonText(error.reason)));
      }
    });
    var buttons = el("div", "screen-actions");
    if (view.status === "sin_catalogo") {
      buttons.appendChild(chartButton(COPY.generate, "generate"));
    } else {
      rows.forEach(function (row) {
        var wrap = el("div", "screen-field");
        wrap.setAttribute("data-role", row.role);
        wrap.appendChild(el("label", "screen-label", row.role));
        var input = el("input", "screen-input");
        input.type = "text";
        input.value = chartValue(row);
        input.setAttribute("data-role-input", row.role);
        input.setAttribute("autocomplete", "off");
        input.addEventListener("input", function () {
          current.chart[row.role] = input.value;
          var live = bodyNode.querySelector('[data-unassigned="true"] .value');
          if (live) live.textContent = String(unassignedNow(rows));
        });
        wrap.appendChild(input);
        var fault = chartRowError(row.role);
        if (fault !== null) {
          wrap.appendChild(el("span", "screen-error", fault));
        } else if (!chartValue(row).trim()) {
          wrap.appendChild(el("span", "screen-hint", COPY.accountsUnassigned));
        }
        bodyNode.appendChild(wrap);
      });
      buttons.appendChild(chartButton(COPY.saveChart, "save"));
    }
    buttons.appendChild(chartButton(COPY.importChart, "import"));
    buttons.appendChild(chartButton(COPY.back, "back"));
    bodyNode.appendChild(buttons);
    if (footNode) footNode.textContent = COPY.chartFooter;
  }

  //: The typed accounts, every row: a blank is *unassigned*, never an error on its own.
  function chartValues() {
    var values = {};
    var rows = (current.view && current.view.rows) || [];
    rows.forEach(function (row) { values[row.role] = chartValue(row); });
    return values;
  }

  function chartSettle(outcome) {
    if (!current || current.screen !== "accounts") return;
    if (!outcome || typeof outcome !== "object") {
      failed({ code: "OPERATION_FAILED" }, "action");
      return;
    }
    current.errors = Array.isArray(outcome.errors) ? outcome.errors : [];
    //: Not `current.detail`: that one names the open history record, and `Esc` reads it.
    current.chartDetail = typeof outcome.detail === "string" ? outcome.detail : null;
    // An accepted save or import is now the file; a refusal keeps what was typed.
    if (outcome.accepted === true && current.chartDetail !== "file_chosen") current.chart = {};
    if (outcome.view) current.view = outcome.view;
    draw("ready");
    if (outcome.accepted === true) document.dispatchEvent(new CustomEvent("sat:state-changed"));
  }

  function chartInvoke(action, values) {
    var params = { screen: "accounts", action: action };
    if (values) params.values = values;
    return bridge.invoke("screen_action", params);
  }

  function chartAct(name) {
    if (!current || current.screen !== "accounts") return Promise.resolve(null);
    if (name === "back") {
      back();
      return Promise.resolve(null);
    }
    var screen = current.screen;
    var step;
    if (name === "generate") {
      step = chartInvoke("generate");
    } else if (name === "save") {
      step = chartInvoke("save", chartValues());
    } else {
      // Importing is two asks: the window's picker names the file (its path stays on the
      // provider), then the import validates it before anything is written.
      step = chartInvoke("pick").then(function (picked) {
        if (!picked || picked.accepted !== true) return picked;
        return chartInvoke("import", {});
      });
    }
    return step.then(
      function (outcome) {
        if (!current || current.screen !== screen) return null;
        chartSettle(outcome);
        return outcome;
      },
      function (error) {
        failed(error, "action");
        return null;
      }
    );
  }

  // --- configuration --------------------------------------------------------

  //: One editable value. A field that offers `options` is a *choice* — the taxpayers this
  //: installation holds — so it is drawn as a dropdown of exactly those names: `cliente`
  //: names a client folder (§7), and a typed name no folder answers to is a refusal waiting
  //: to happen. Every other field stays a text box, except the two special cases below:
  //: `secret` draws a masked input with a show/hide control (a password is typed here and
  //: never read back), and an `action` field is filled by the window's own picker.
  //:
  //: The page owns all three drawings; the provider only says which field is which.
  function fieldElement(field) {
    var options = Array.isArray(field.options) ? field.options : [];
    // `cliente` is always a choice, even with no folder to offer: a typed name is never a
    // taxpayer, and the neutral option is what "nobody selected" looks like.
    if (!options.length && field.field !== "cliente") {
      var input = el("input", "screen-input");
      input.type = field.secret === true ? "password" : "text";
      // A read-only field is *reported*, not offered: the folder is chosen with the window's
      // own picker and the régimen comes from the constancia. Drawing it as an editable box
      // would invite a value the application refuses (§B5).
      if (field.read_only === true) {
        input.readOnly = true;
        input.classList.add("is-readonly");
      }
      if (field.secret === true) {
        input.setAttribute("autocomplete", "new-password");
        input.setAttribute("spellcheck", "false");
      }
      return input;
    }
    var select = el("select", "screen-input");
    var unselected = el("option", null, COPY.unselected);
    unselected.value = "";
    select.appendChild(unselected);
    options.forEach(function (option) {
      var node = el("option", null, option);
      node.value = option;
      select.appendChild(node);
    });
    return select;
  }

  //: The show/hide control beside a masked field. Presentation only: it flips the input's
  //: `type`, which is the browser's own masking, and it never reads the value.
  function secretToggle(input) {
    var button = el("button", "screen-button", COPY.show);
    button.type = "button";
    button.setAttribute("data-secret-toggle", "true");
    button.addEventListener("click", function (event) {
      event.preventDefault();
      var hidden = input.type === "password";
      input.type = hidden ? "text" : "password";
      button.textContent = hidden ? COPY.hide : COPY.show;
    });
    return button;
  }

  //: A picker's trigger: one action, no value, and it works for all three of them (the data
  //: folder and the two FIEL files) because the provider names the action on the field.
  function pickButton(field) {
    var button = el("button", "screen-button", pickLabel(field.action));
    button.type = "button";
    button.setAttribute("data-pick", field.action);
    button.addEventListener("click", function (event) {
      event.preventDefault();
      pick(field.action);
    });
    return button;
  }

  function pickLabel(action) {
    if (action === "certificate") return "ELEGIR .CER";
    if (action === "private_key") return "ELEGIR .KEY";
    if (action === "csf") return "ELEGIR CSF";
    return "ELEGIR CARPETA";
  }

  //: Import the picked constancia: the one action that *creates the taxpayer* here, in
  //: Configuration, instead of leaving it to a Process run (§2). The provider validates the
  //: identity and persists the profile; a refusal comes back on the constancia's own field.
  function importButton() {
    var button = el("button", "screen-button", COPY.importCsf);
    button.type = "button";
    button.setAttribute("data-import", "csf");
    button.addEventListener("click", function (event) {
      event.preventDefault();
      importArtifact("csf");
    });
    return button;
  }

  function importArtifact(kind) {
    if (!current || current.running || current.importing) return Promise.resolve(null);
    // The operation starts *now*, and the panel says so in its own body — not only on the
    // transient status line, which a person can miss while the request is in flight.
    current.importing = true;
    bodyNode.appendChild(note(COPY.importing));
    if (render) render.notice(COPY.importing);
    return bridge.invoke("screen_action", {
      screen: "configure",
      action: "import",
      values: { kind: kind }
    }).then(
      function (outcome) {
        current.importing = false;
        settle(outcome);
        reportImport(outcome);
        if (outcome && outcome.accepted === true) {
          document.dispatchEvent(new CustomEvent("sat:state-changed"));
        }
        return outcome;
      },
      function (error) {
        // A transport failure must also *end*: the panel says the validation did not finish
        // instead of leaving the loading line on screen forever.
        current.importing = false;
        failed(error, "action");
        return null;
      }
    );
  }

  //: The terminal sentence of one import, drawn in the panel so the outcome is visible
  //: without navigating away. Success names what was extracted; a refusal names the reason.
  function reportImport(outcome) {
    if (!current || !bodyNode) return;
    if (!outcome || typeof outcome !== "object") {
      bodyNode.appendChild(note(COPY.importFailed));
      return;
    }
    if (outcome.accepted === true) {
      // The extracted facts are drawn *once*, by the CONSTANCIA section itself (§3.1). The
      // confirmation only says the validation finished, so razón social/régimen are never
      // printed twice in the same screen.
      bodyNode.appendChild(note(COPY.importOk));
      if (render) render.notice(COPY.importOk);
      return;
    }
    var said = detailText(outcome.detail);
    var text = COPY.importFailed + (said === null ? "" : ": " + said);
    bodyNode.appendChild(note(text));
    // The header must not keep "LEYENDO LA CONSTANCIA…": it says how the import ended, in
    // the same words as the panel.
    if (render) render.notice(text);
  }

  //: The terminal sentence of one pick. Choosing a constancia **is** its validation (§1), so
  //: the import's own success/refusal sentences are printed here — in the panel *and* on the
  //: header, which would otherwise stay on "ABRIENDO EL SELECTOR…". A `.cer`, a `.key` or a
  //: folder keeps the plain "what was chosen" sentence its detail already names.
  function reportPick(outcome, action) {
    if (!current || !bodyNode) return;
    var detail = outcome && typeof outcome === "object" ? String(outcome.detail || "") : "";
    if (action === "csf" && detail !== "file_chosen") {
      var said = detail === "csf_imported" ? null : detailText(detail);
      var text =
        detail === "csf_imported"
          ? COPY.importOk
          : COPY.importFailed + (said === null ? "" : ": " + said);
      bodyNode.appendChild(note(text));
      if (render) render.notice(text);
      return;
    }
    var chosen = detailText(detail);
    if (render) render.notice(chosen === null ? COPY.refused : chosen);
  }

  //: Ask the window for a path. The folder and the two files are the same round trip: an
  //: action, no value, and a view that comes back with the *name* the picker answered.
  function pick(action) {
    if (!current || current.running) return Promise.resolve(null);
    if (render) render.notice(action === "folder" ? COPY.choosing : COPY.picking);
    var params = { screen: "configure", action: action === "folder" ? "choose" : "pick" };
    // The picks are told apart by a value, because they are one action to the provider.
    if (action !== "folder") params.values = { file: action, credencial_rfc: draftOf("credencial_rfc") };
    return bridge.invoke("screen_action", params).then(
      function (outcome) {
        settle(outcome);
        reportPick(outcome, action);
        if (outcome && outcome.accepted === true) {
          document.dispatchEvent(new CustomEvent("sat:state-changed"));
        }
        return outcome;
      },
      function (error) {
        failed(error, "action");
        return null;
      }
    );
  }

  //: Whether the one save has credentials to install: a registration (`CREAR CLIENTE`) always
  //: does, and an existing client does when both files were picked and not installed yet —
  //: the provider says so with the `credentials_pending` hint.
  function installPending() {
    if (!current) return false;
    if (current.creating === true) return true;
    var hints = (current.view && current.view.hints) || [];
    return hints.indexOf("credentials_pending") >= 0;
  }

  //: The save's real prerequisites. A save with nothing to install is always possible; one
  //: that installs needs both file names (picked now or already installed), a password —
  //: typed here or available from the provider (its hint says *where*, never the value) —
  //: and, for a new client, the RFC.
  function canInstall() {
    if (!current) return false;
    if (!installPending()) return true;
    if (current.creating === true && !String(draftOf("credencial_rfc") || "").trim()) return false;
    if (!draftOf("credencial_cer") || !draftOf("credencial_llave")) return false;
    if (draftOf("credencial_password")) return true;
    var hints = (current.view && current.view.hints) || [];
    for (var i = 0; i < hints.length; i += 1) {
      if (hints[i] === "password_source_file" || hints[i] === "password_source_keyring") return true;
    }
    return false;
  }

  //: The one main button. It saves the configuration and installs the credentials when there
  //: are any to install; it is disabled while its prerequisites are unmet, so a click can
  //: never produce a false success state.
  function installButton() {
    var button = el("button", "screen-button", COPY.install);
    button.type = "button";
    button.setAttribute("data-credentials-install", "true");
    if (!canInstall()) {
      button.disabled = true;
      button.classList.add("is-disabled");
    }
    button.addEventListener("click", function (event) {
      event.preventDefault();
      saveConfiguration(false);
    });
    return button;
  }

  function createClientButton(enabled) {
    var button = el("button", "screen-button", COPY.createClient);
    button.type = "button";
    button.setAttribute("data-create-client", "true");
    if (!enabled) {
      button.disabled = true;
      button.classList.add("is-disabled");
    }
    button.addEventListener("click", function (event) {
      event.preventDefault();
      current.creating = true;
      current.draft = {};
      current.errors = [];
      current.index = 0;
      draw("ready");
    });
    return button;
  }

  function cancelCreateButton() {
    var button = el("button", "screen-button", COPY.cancelCreate);
    button.type = "button";
    button.setAttribute("data-create-cancel", "true");
    button.addEventListener("click", function (event) {
      event.preventDefault();
      current.creating = false;
      current.draft = {};
      current.errors = [];
      draw("ready");
    });
    return button;
  }

  //: Choose a taxpayer (or the neutral option). The previous taxpayer's view is dropped
  //: *before* the request leaves, so no file name, status or credential of the old one can
  //: be on screen while the new one is resolved; the answer redraws from the provider's view.
  function selectClient(name) {
    if (!current || current.running || current.installing) return Promise.resolve(null);
    current.installing = true;
    current.creating = false;
    current.draft = {};
    current.errors = [];
    current.saved = false;
    current.detail = null;
    current.confirmReplace = false;
    current.view = null;
    clear(bodyNode);
    bodyNode.appendChild(note(COPY.selectingClient));
    if (render) render.notice(COPY.selectingClient);
    return invokeConfigure("save", { cliente: name }).then(
      function (outcome) {
        current.installing = false;
        settle(outcome);
        var ok = outcome && outcome.accepted === true;
        var text = ok
          ? (name ? COPY.clientSelected + ": " + name : COPY.clientCleared)
          : COPY.saveFailed + failureSuffix(outcome);
        bodyNode.appendChild(note(text));
        if (render) render.notice(text);
        if (ok) document.dispatchEvent(new CustomEvent("sat:state-changed"));
        return outcome;
      },
      function (error) {
        current.installing = false;
        failed(error, "action");
        return null;
      }
    );
  }

  //: A refused outcome's reason as an actionable sentence: the first field error's code
  //: (the provider's own) or, failing that, its detail. A code this build does not know
  //: yields nothing rather than an identifier shown to a person.
  function failureSuffix(outcome) {
    var text = failureReason(outcome);
    return text === null ? "" : ": " + text;
  }

  function failureReason(outcome) {
    if (!outcome || typeof outcome !== "object") return null;
    var errors = Array.isArray(outcome.errors) ? outcome.errors : [];
    for (var i = 0; i < errors.length; i += 1) {
      var code = errors[i].reason;
      if (Object.prototype.hasOwnProperty.call(REASONS, code)) {
        var named = code === "required" && Object.prototype.hasOwnProperty.call(FIELD_NAMES, errors[i].field);
        return named ? fieldName(errors[i].field) + ": " + REASONS[code] : REASONS[code];
      }
      var said = detailText(code);
      if (said !== null) return said;
    }
    return detailText(outcome.detail);
  }

  function invokeConfigure(action, values) {
    return bridge.invoke("screen_action", { screen: "configure", action: action, values: values });
  }

  //: `GUARDAR CONFIGURACIÓN`: the one save. An existing client saves its settings and then
  //: installs the picked pair when there is one; a new client installs first (that is what
  //: creates its folder) and then saves the selection. Success is reported only for the
  //: steps that really succeeded, and every terminal branch clears the busy state.
  //: `confirm` answers "replace the installed pair?": the settings step already ran, so
  //: only the installation is repeated.
  function saveConfiguration(confirm) {
    if (!current || current.running || current.installing) return Promise.resolve(null);
    var creating = current.creating === true;
    var installing = confirm || installPending();
    var settings = submitted();
    var rfc = String(draftOf("credencial_rfc") || "").trim().toUpperCase();
    var credentials = { credencial_rfc: draftOf("credencial_rfc"), credencial_password: draftOf("credencial_password") };
    if (confirm) credentials.confirm = "1";
    current.installing = true;
    bodyNode.appendChild(note(COPY.saving));
    if (render) render.notice(COPY.saving);

    function finish(text, outcome, changed) {
      if (!current) return;
      current.installing = false;
      if (outcome) settle(outcome);
      bodyNode.appendChild(note(text));
      if (render) render.notice(text);
      if (changed) document.dispatchEvent(new CustomEvent("sat:state-changed"));
    }
    function fail(error) {
      if (current) current.installing = false;
      failed(error, "action");
      return null;
    }
    function installed(saved, outcome) {
      var prefix = saved ? COPY.saved + ". " : "";
      if (outcome && outcome.accepted === true) {
        var said = detailText(outcome.detail);
        var plain = outcome.detail === "credentials_installed" || said === null;
        finish(plain ? (saved ? COPY.savedInstalled : COPY.credentialsInstalled) : prefix + said, outcome, true);
      } else if (outcome && outcome.detail === "credentials_confirm_replace") {
        finish(prefix + detailText(outcome.detail), outcome, saved);
      } else {
        finish((saved ? COPY.savedNotInstalled : COPY.installFailed) + failureSuffix(outcome), outcome, saved);
      }
      return outcome;
    }

    if (confirm) {
      return invokeConfigure("install", credentials).then(function (outcome) { return installed(false, outcome); }, fail);
    }
    if (creating) {
      return invokeConfigure("install", credentials).then(function (outcome) {
        if (!outcome || outcome.accepted !== true) return installed(false, outcome);
        settings.cliente = rfc;
        return invokeConfigure("save", settings).then(function (saved) {
          if (saved && saved.accepted === true) {
            current.creating = false;
            current.draft = {};
            finish(COPY.savedInstalled, saved, true);
          } else {
            finish(COPY.createdNotSelected + failureSuffix(saved), saved, true);
          }
          return saved;
        }, fail);
      }, fail);
    }
    return invokeConfigure("save", settings).then(function (saved) {
      if (!saved || saved.accepted !== true) {
        finish(COPY.saveFailed + failureSuffix(saved), saved, false);
        return saved;
      }
      if (!installing) {
        finish(saved.detail === "saved_for_session" ? COPY.savedSession : COPY.saved, saved, true);
        return saved;
      }
      return invokeConfigure("install", credentials).then(function (outcome) { return installed(true, outcome); }, fail);
    }, fail);
  }

  //: One field's current text: what the person typed, falling back to what the screen showed.
  function draftOf(field) {
    if (current && current.draft && current.draft[field] !== undefined) {
      return current.draft[field];
    }
    // A registration starts blank: nothing the view carries for another taxpayer's credentials
    // may pre-fill it, whatever the provider sent.
    if (current && current.creating === true && field.indexOf("credencial_") === 0) return "";
    var fields = (current && current.view && current.view.fields) || [];
    for (var i = 0; i < fields.length; i += 1) {
      if (fields[i].field === field) return fields[i].value;
    }
    return "";
  }

  function drawForm(view) {
    var fields = Array.isArray(view.fields) ? view.fields : [];
    drawReadiness(view);
    if (!current.draft) current.draft = {};
    if (!fields.length) bodyNode.appendChild(note("SIN CAMPOS"));
    var group = null;
    fields.forEach(function (field, index) {
      if (field.group && field.group !== group) {
        // The panel carries two forms: the stored settings and the FIEL installation. They are
        // told apart by the provider's own `group`, never by the page reading field names.
        group = field.group;
        if (group !== "configuracion") {
          bodyNode.appendChild(rule());
          bodyNode.appendChild(note(groupTitle(group)));
        }
      }
      var row = el("div", "screen-form-row");
      row.appendChild(el("span", "name", fieldName(field.field)));
      var input = fieldElement(field);
      input.setAttribute("data-field", field.field);
      input.setAttribute("aria-label", fieldName(field.field));
      input.value =
        current.draft[field.field] === undefined ? field.value : current.draft[field.field];
      input.addEventListener("focus", function () {
        current.index = index;
        paintFocus();
      });
      var remember = function () {
        current.draft[field.field] = input.value;
        current.saved = false;
        current.errors = [];
      };
      input.addEventListener("input", remember);
      // A dropdown answers with `change` as well as `input`; a text box only with the
      // latter. Listening to both keeps one handler for both kinds of field.
      input.addEventListener("change", remember);
      input.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          // One keypress, one layer: the field consumes the key so the menu above it
          // never reads the same `Esc` as its own (app.js drops a handled keypress).
          if (event.repeat) {
            event.preventDefault();
            return;
          }
          back();
          event.preventDefault();
          event.stopPropagation();
          return;
        }
        if (input.tagName === "SELECT" && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
          // A dropdown moves through its own options with the arrows; the form's focus ring
          // would otherwise swallow the key and the choice could not be changed.
          return;
        }
        var handled = formKey(event.key);
        if (handled) event.preventDefault();
      });
      row.appendChild(input);
      if (field.secret === true) row.appendChild(secretToggle(input));
      // A value the window must supply has one way in: its own picker. The path it returns is
      // the application's to keep — this button never shows or accepts one (§B5).
      if (field.action) row.appendChild(pickButton(field));
      bodyNode.appendChild(row);

      var error = errorFor(field.field);
      if (error) bodyNode.appendChild(note(fieldName(field.field) + ": " + error));
    });
    bodyNode.appendChild(rule());
    var formError = errorFor(null);
    if (formError) bodyNode.appendChild(note(formError));
    // A constancia the application *found* but has not validated yet: the accountant needs
    // to see that the file is recognised and that one action remains, not an empty row.
    var csfName = draftOf("csf_archivo");
    var csfState = draftOf("csf_estado");
    if (csfName && csfState !== "valid") {
      bodyNode.appendChild(note(COPY.csfDetected + ": " + String(csfName)));
    }
    // The pair is on disk and a different one was submitted: a person has to say so, and this
    // is the button that says it. Drawn only when the provider asked (never assumed).
    if (current.confirmReplace) {
      bodyNode.appendChild(note(COPY.confirmReplace));
      bodyNode.appendChild(confirmButton());
    }
    if (current.detail === "credentials_installed" ||
        current.detail === "credentials_unchanged" ||
        current.detail === "credentials_replaced") {
      bodyNode.appendChild(note(detailText(current.detail)));
    }
    if (current.saved) bodyNode.appendChild(note(savedText(current.savedDetail)));
    bodyNode.appendChild(installButton());
    if (!canInstall()) bodyNode.appendChild(note(COPY.installBlocked));
    if (footNode) footNode.textContent = "TAB · CAMPO    ESC · VOLVER";
    paintFocus();
    focusField(current.index);
  }

  //: One heading per form, in the panel's own words.
  function groupTitle(group) {
    if (group === "credenciales") return COPY.credentials;
    if (group === "contribuyente") return "CONTRIBUYENTE Y CONSTANCIA";
    return "CONFIGURACIÓN";
  }

  //: `[C]`'s readiness strip: each prerequisite, and the *next* thing to do. This is what
  //: makes Configuration a guided first step instead of a form whose gaps a person guesses.
  function drawReadiness(view) {
    var items = Array.isArray(view.readiness) ? view.readiness : [];
    if (!items.length) return;
    bodyNode.appendChild(note(COPY.readiness));
    items.forEach(function (item) {
      var label = Object.prototype.hasOwnProperty.call(READINESS, item.item)
        ? READINESS[item.item]
        : String(item.item).toUpperCase();
      var said = item.ready ? "LISTO" : detailText(item.detail);
      bodyNode.appendChild(line(item.ready ? "\u2713" : "\u2717", label, said === null ? COPY.nothing : said));
    });
    var next = null;
    for (var i = 0; i < items.length; i += 1) {
      if (!items[i].ready) {
        next = items[i];
        break;
      }
    }
    bodyNode.appendChild(
      note(
        next === null
          ? "CONFIGURACIÓN COMPLETA"
          : "SIGUIENTE: " +
              (Object.prototype.hasOwnProperty.call(READINESS, next.item)
                ? READINESS[next.item]
                : String(next.item).toUpperCase())
      )
    );
    bodyNode.appendChild(rule());
  }

  //: The answer to "replace the pair that is already installed?".
  function confirmButton() {
    var button = el("button", "screen-button", COPY.replace);
    button.type = "button";
    button.setAttribute("data-credentials-confirm", "true");
    button.addEventListener("click", function (event) {
      event.preventDefault();
      saveConfiguration(true);
    });
    return button;
  }

  //: The reason a field was refused, or the form-level one when `field` is `null`.
  function errorFor(field) {
    var errors = current.errors || [];
    for (var i = 0; i < errors.length; i += 1) {
      var name = errors[i].field;
      if (field === null ? name === "configuracion" : name === field) {
        return reasonText(errors[i].reason);
      }
    }
    return null;
  }

  function paintFocus() {
    if (!bodyNode) return;
    var inputs = bodyNode.querySelectorAll(".screen-input");
    for (var i = 0; i < inputs.length; i += 1) {
      inputs[i].classList.toggle("is-focused", i === current.index);
    }
  }

  function focusField(index) {
    if (!bodyNode) return;
    var inputs = bodyNode.querySelectorAll(".screen-input");
    if (!inputs.length) return;
    current.index = (index + inputs.length) % inputs.length;
    paintFocus();
    inputs[current.index].focus();
  }

  //: The submitted form: what the person typed, falling back to what the screen showed.
  //: Read-only fields are never submitted — the application owns those values (the folder and
  //: the two FIEL files are the pickers' answers, the régimen is the constancia's), and a
  //: submission that echoed them back would be a page claiming a value it cannot set.
  //: Only the ``configuracion`` group is a settings save: the credentials form has its own
  //: button and its own action, so a save can never install a FIEL.
  function submitted() {
    var values = {};
    var fields = (current.view && current.view.fields) || [];
    fields.forEach(function (field) {
      if (field.read_only === true) return;
      if (field.group && field.group !== "configuracion") return;
      values[field.field] =
        current.draft && current.draft[field.field] !== undefined
          ? current.draft[field.field]
          : field.value;
    });
    return values;
  }

  function formKey(name) {
    if (!current) return false;
    if (name === "Enter") {
      run();
      return true;
    }
    if (name === "ArrowDown") {
      focusField(current.index + 1);
      return true;
    }
    if (name === "ArrowUp") {
      focusField(current.index - 1);
      return true;
    }
    if (name === "Tab") {
      focusField(current.index + 1);
      return true;
    }
    return false;
  }

  // --- acting ---------------------------------------------------------------

  function run() {
    if (!current) return Promise.resolve(null);
    var screen = current.screen;
    var action = ACTIONS[screen];
    if (!action) return Promise.resolve(null);
    if (current.running) {
      if (render) render.notice(COPY.running);
      return Promise.resolve(null);
    }
    var params = { screen: screen, action: action };
    if (screen === "download") {
      // Both dates, and only when both are present: a half-filled range is not a request,
      // so the provider answers `missing_date_range` instead of the transport refusing a
      // one-sided parameter. The offered month is never sent — the dates are the request.
      if (current.desde && current.hasta) {
        params.desde = current.desde;
        params.hasta = current.hasta;
      }
    } else if (current.period) {
      params.period = current.period;
    }
    if (screen === "configure") params.values = submitted();
    if (footNode && (screen === "download" || screen === "process")) {
      footNode.textContent = "ESPERANDO AL MOTOR";
    }
    return bridge.invoke("screen_action", params).then(
      function (outcome) {
        if (!current || current.screen !== screen) return null;
        settle(outcome);
        // Whatever the screen just did may have changed the application's state (a
        // contributor onboarded, a configuration saved), so the header is told to read
        // again. Only an *accepted* action changed anything; a refusal did not.
        if (outcome && outcome.accepted === true) {
          document.dispatchEvent(new CustomEvent("sat:state-changed"));
        }
        return outcome;
      },
      function (error) {
        failed(error, "action");
        return null;
      }
    );
  }

  function settle(outcome) {
    if (!outcome || typeof outcome !== "object") {
      failed({ code: "OPERATION_FAILED" }, "action");
      return;
    }
    if (current.screen === "configure") {
      current.errors = Array.isArray(outcome.errors) ? outcome.errors : [];
      current.detail = typeof outcome.detail === "string" ? outcome.detail : null;
      // Two accepted details are a settings save; the credential ones are their own sentences
      // and must not be drawn as "GUARDADO".
      current.saved =
        outcome.accepted === true &&
        current.errors.length === 0 &&
        (current.detail === "saved" || current.detail === "saved_for_session");
      current.savedDetail = current.saved ? outcome.detail : null;
      // The provider asks before overwriting a different pair; this is how the page knows to
      // draw the button that answers it.
      current.confirmReplace =
        outcome.accepted !== true && current.detail === "credentials_confirm_replace";
      if (current.saved) current.draft = {};
      if (outcome.view) current.view = outcome.view;
      draw("ready");
      return;
    }
    if (current.screen === "verify") {
      if (outcome.view) current.view = outcome.view;
      draw("ready");
      return;
    }
    if (current.screen === "accounts") {
      chartSettle(outcome);
      return;
    }
    if (outcome.accepted !== true) {
      // Refused, and the reason is the provider's own: a refused run never starts. A code
      // this build names is written as its sentence; an unknown one is shown uppercased
      // rather than hidden, so a missing date or a bad range is never a silent no-op.
      current.report = null;
      current.running = false;
      var why = detailText(outcome.detail);
      bodyNode.appendChild(
        note(why !== null ? why : String(outcome.detail || COPY.refused).toUpperCase())
      );
      // Nothing is running, so the footer must stop saying the engine is being awaited.
      if (footNode) footNode.textContent = "ENTER · EJECUTAR    ESC · VOLVER";
      publish("refused");
      return;
    }
    current.running = true;
    current.report = null;
    current.activity = null;
    current.completed = null;
    current.total = null;
    current.progressPeriod = null;
    current.progressDirection = null;
    current.phase = null;
    current.waitedSeconds = null;
    draw("running");
    poll();
  }

  //: Poll the operation channel until it is no longer running, then draw its report.
  function poll() {
    if (!current) return;
    var mine = sequence;
    timer = setTimeout(function () {
      timer = null;
      if (!current || sequence !== mine) return;
      bridge.invoke("get_progress", {}).then(
        function (snapshot) {
          if (!current || sequence !== mine) return;
          var running = Boolean(snapshot && snapshot.running === true);
          current.running = running;
          current.activity = (snapshot && snapshot.activity) || null;
          current.progressPeriod = (snapshot && snapshot.period) || null;
          current.progressDirection = (snapshot && snapshot.direction) || null;
          current.phase = (snapshot && snapshot.phase) || null;
          current.waitedSeconds =
            snapshot && typeof snapshot.waited_seconds === "number" ? snapshot.waited_seconds : null;
          current.completed =
            snapshot && typeof snapshot.completed === "number" ? snapshot.completed : null;
          current.total = snapshot && typeof snapshot.total === "number" ? snapshot.total : null;
          if (running) {
            draw("running");
            poll();
            return;
          }
          current.report = (snapshot && snapshot.report) || null;
          draw("done");
        },
        function (error) {
          if (!current || sequence !== mine) return;
          failed(error, "progress");
        }
      );
    }, POLL_MS);
  }

  // --- navigation -----------------------------------------------------------

  //: How many rows the open screen currently offers the pointer and the keyboard.
  function rowCount() {
    if (!current) return 0;
    var view = current.view || {};
    if (current.screen === "history") {
      return current.detail ? 0 : (view.records || []).length;
    }
    if (current.screen === "download" || current.screen === "process") {
      return (view.periods || []).length;
    }
    return 0;
  }

  function choose(index) {
    if (!current) return;
    var rows = rowCount();
    if (rows < 1) return;
    current.index = (index + rows) % rows;
    if (current.screen === "download" || current.screen === "process") {
      var periods = (current.view && current.view.periods) || [];
      if (periods[current.index]) current.period = periods[current.index];
    }
    if (current.screen === "download") {
      // A suggestion is a convenience: choosing one fills the two required dates, which
      // are still the only thing the run sends.
      var bounds = monthBounds(current.period);
      if (bounds) {
        current.desde = bounds.desde;
        current.hasta = bounds.hasta;
      }
    }
    draw("ready");
  }

  function openRecord() {
    if (!current || current.screen !== "history" || current.detail) return Promise.resolve(null);
    var records = (current.view && current.view.records) || [];
    var record = records[current.index];
    if (!record) return Promise.resolve(null);
    current.detail = record.run_id;
    current.index = 0;
    return query();
  }

  //: `Esc` inside a screen: the detail goes back to the list, a list goes back to the menu.
  function back() {
    if (!current) return false;
    if (current.detail) {
      current.detail = null;
      current.index = 0;
      query();
      return true;
    }
    return close();
  }

  //: Everything the keyboard means while a screen is open. Returns whether it was handled,
  //: so the menu's own handler never acts on a key a screen already used.
  function key(name) {
    if (!current) return false;
    if (name === "Escape") return back();
    if (current.screen === "configure") {
      // Typing belongs to the focused input; a form is not a menu.
      return formKey(name) || name.length === 1;
    }
    if (current.screen === "accounts") {
      // Typing belongs to the focused account field and no bare key runs an action: the
      // buttons do. Tab and the arrows only move focus; Enter on a field does nothing.
      if (name === "Tab" || name === "ArrowDown" || name === "ArrowUp") {
        return formKey(name);
      }
      return name.length === 1;
    }
    if (window.SatScreens && Object.prototype.hasOwnProperty.call(SCREENS, name)) {
      // A menu key is a jump: the surface has one keyboard, not two.
      show(SCREENS[name]);
      return true;
    }
    var digit = /^[1-9]$/.test(name) ? parseInt(name, 10) - 1 : -1;
    if (digit >= 0) {
      choose(digit);
      return true;
    }
    if (name === "ArrowDown") {
      choose(current.index + 1);
      return true;
    }
    if (name === "ArrowUp") {
      choose(current.index - 1);
      return true;
    }
    if (name === "Enter") {
      if (current.screen === "history" && !current.detail) {
        openRecord();
      } else {
        run();
      }
      return true;
    }
    return false;
  }

  // --- the surface ----------------------------------------------------------

  window.SatScreens = {
    //: The screen a menu key names, or `null` for lifecycle keys (`S`).
    screenOf: function (name) {
      return Object.prototype.hasOwnProperty.call(SCREENS, name) ? SCREENS[name] : null;
    },
    open: function (name) {
      var screen = window.SatScreens.screenOf(name);
      if (!screen && Object.prototype.hasOwnProperty.call(TITLES, name)) screen = name;
      if (!screen) return Promise.resolve(null);
      return show(screen);
    },
    close: close,
    back: back,
    isOpen: isOpen,
    key: key,
    //: The open screen's name, for a spec or a probe — never for the product's own logic.
    current: function () {
      return current ? current.screen : null;
    }
  };
})();
