/**
 * CENLAC - copia diaria automática en Google Drive.
 *
 * Este programa corre en la cuenta de Google del centro (respaldocenlac@gmail.com), dentro de Google Apps Script
 * (https://script.google.com). Todos los días, a la hora elegida, le pide a CENLAC la copia completa
 * (el programa y TODOS los datos) y la guarda en la carpeta privada "CENLAC copias" de Google Drive.
 * No hace falta ninguna PC prendida. Si un día no puede, manda un correo a esta misma cuenta.
 *
 * Cómo activarlo: ver COMO-ACTIVARLA.txt (en esta misma carpeta del repositorio).
 * Solo lee CENLAC: no modifica ni borra nada de la base.
 */

// ===== LO ÚNICO PARA COMPLETAR =====
// La dirección con la que abren CENLAC (la misma de los celulares), sin barra al final.
var DIRECCION = 'https://cenlac.onrender.com';
// Hora del día (0 a 23, hora de Argentina) en la que se hace la copia. Google la hace dentro de esa hora.
var HORA = 13;
// ===================================

var CARPETA = 'CENLAC copias';
var DIAS_GUARDADOS = 60;           // copias diarias de los últimos 60 días; las del día 1 de cada mes, siempre
var ZONA = 'America/Argentina/Buenos_Aires';
var PROPIEDAD_CLAVE = 'CLAVE_COPIA_DRIVE';


/** PASO 1: correr una vez. Crea la clave, la carpeta y la tarea diaria. */
function instalar() {
  var props = PropertiesService.getScriptProperties();
  var clave = props.getProperty(PROPIEDAD_CLAVE);
  if (!clave) {
    clave = (Utilities.getUuid() + Utilities.getUuid()).replace(/-/g, '');  // 64 caracteres al azar
    props.setProperty(PROPIEDAD_CLAVE, clave);
  }
  var carpeta = carpetaDeCopias_();

  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'copiaDiaria') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('copiaDiaria').timeBased().everyDays(1).atHour(HORA).inTimezone(ZONA).create();

  Logger.log('LISTO. La copia se hará todos los días entre las ' + HORA + ':00 y las ' + HORA + ':59.');
  Logger.log('Carpeta de las copias en Drive: ' + carpeta.getUrl());
  Logger.log('AHORA: copie la clave de la línea de abajo y péguela en Render > Environment,');
  Logger.log('con el nombre (Key) CLAVE_COPIA_DRIVE. No la mande por chat ni por correo.');
  Logger.log(clave);
}


/** PASO 2: correr una vez, después de cargar la clave en Render, para probar. */
function probarAhora() {
  var resultado = hacerCopia_();
  Logger.log('PRUEBA CORRECTA: ' + resultado);
}


/** La corre sola la tarea diaria. */
function copiaDiaria() {
  try {
    var resultado = hacerCopia_();
    console.log(resultado);
  } catch (e) {
    console.error(e.message);
    avisar_(e);
  }
}


/** Para dejar de hacer copias (las ya guardadas quedan en Drive). */
function desinstalar() {
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  Logger.log('Listo: no se harán más copias. Las ya guardadas siguen en la carpeta ' + CARPETA + '.');
}


// ----- De acá para abajo no hace falta tocar nada -----

function hacerCopia_() {
  var clave = PropertiesService.getScriptProperties().getProperty(PROPIEDAD_CLAVE);
  if (!clave) throw new Error('Falta correr "instalar" (paso 1).');
  var direccion = DIRECCION.replace(/\/+$/, '');
  var carpeta = carpetaDeCopias_();

  despertar_(direccion);
  var respuesta = pedir_(direccion + '/copia/completa', clave, 4);
  var zip = respuesta.getBlob().setContentType('application/zip');

  // Se comprueba que sea un .zip sano con la base adentro antes de guardarlo.
  var partes;
  try {
    partes = Utilities.unzip(zip);
  } catch (e) {
    throw new Error('Lo que mandó CENLAC no es un .zip válido.');
  }
  var base = null, lista = null;
  partes.forEach(function (p) {
    if (p.getName() === 'cenlac/registro.db') base = p;
    if (p.getName() === 'consentimientos.txt') lista = p;
  });
  if (!base || base.getBytes().length < 1024) throw new Error('La copia llegó sin la base de datos.');

  var nombre = 'cenlac-copia-' + Utilities.formatDate(new Date(), ZONA, 'yyyy-MM-dd') + '.zip';
  var anteriores = carpeta.getFilesByName(nombre);
  while (anteriores.hasNext()) anteriores.next().setTrashed(true);  // si se corrió dos veces el mismo día
  carpeta.createFile(zip.setName(nombre));
  var mb = Math.round(zip.getBytes().length / 1048576 * 10) / 10;

  // Consentimientos firmados: se bajan solo los que todavía no están en Drive.
  var nuevos = 0, fallidos = 0;
  var archivos = lista ? lista.getDataAsString('UTF-8').split(/\r?\n/).filter(String) : [];
  if (archivos.length) {
    var carpetaCons = subcarpeta_(carpeta, 'consentimientos');
    archivos.forEach(function (archivo) {
      if (carpetaCons.getFilesByName(archivo).hasNext()) return;
      try {
        var r = pedir_(direccion + '/copia/consentimiento/' + encodeURIComponent(archivo), clave, 2);
        carpetaCons.createFile(r.getBlob().setName(archivo));
        nuevos++;
      } catch (e) {
        fallidos++;
      }
    });
  }

  limpiar_(carpeta);

  var texto = 'OK  ' + nombre + ' (' + mb + ' MB). Consentimientos nuevos: ' + nuevos + '.';
  if (fallidos) texto += ' No se pudieron bajar ' + fallidos + ' consentimiento(s); se reintenta mañana.';
  anotar_(carpeta, texto);
  return texto;
}


/** Render gratis "duerme" la aplicación: el primer pedido puede tardar un par de minutos. */
function despertar_(direccion) {
  for (var i = 0; i < 6; i++) {
    try {
      var r = UrlFetchApp.fetch(direccion + '/ingresar', { muteHttpExceptions: true, followRedirects: false });
      if (r.getResponseCode() < 500) return;
    } catch (e) { /* todavía despertando */ }
    Utilities.sleep(30 * 1000);
  }
}


function pedir_(url, clave, intentos) {
  var ultimo = '';
  for (var i = 1; i <= intentos; i++) {
    try {
      var r = UrlFetchApp.fetch(url, {
        headers: { 'X-Clave-Copia': clave },
        muteHttpExceptions: true,
        followRedirects: false
      });
      var codigo = r.getResponseCode();
      if (codigo === 200) return r;
      if (codigo === 403) {
        throw new Error('CENLAC no aceptó la clave. Revise que en Render, Environment, esté CLAVE_COPIA_DRIVE ' +
                        'con la clave que mostró "instalar" (y que Render haya terminado de reiniciar).');
      }
      if (codigo === 404) throw new Error('No encontrado: ' + url);
      ultimo = 'CENLAC respondió con el código ' + codigo + '.';
    } catch (e) {
      if (/no aceptó la clave|No encontrado/.test(e.message)) throw e;
      ultimo = e.message;
    }
    if (i < intentos) Utilities.sleep(45 * 1000);
  }
  throw new Error('CENLAC no respondió (' + ultimo + ')');
}


/** Se borran (a la papelera de Drive) las copias de más de 60 días, salvo las del día 1 de cada mes. */
function limpiar_(carpeta) {
  var hoy = Utilities.formatDate(new Date(), ZONA, 'yyyy-MM-dd').split('-');
  var limite = new Date(Number(hoy[0]), Number(hoy[1]) - 1, Number(hoy[2]) - DIAS_GUARDADOS);
  var archivos = carpeta.getFiles();
  while (archivos.hasNext()) {
    var f = archivos.next();
    var m = /^cenlac-copia-(\d{4})-(\d{2})-(\d{2})\.zip$/.exec(f.getName());
    if (!m || m[3] === '01') continue;
    if (new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) < limite) f.setTrashed(true);
  }
}


function carpetaDeCopias_() {
  var carpetas = DriveApp.getRootFolder().getFoldersByName(CARPETA);
  return carpetas.hasNext() ? carpetas.next() : DriveApp.getRootFolder().createFolder(CARPETA);
}


function subcarpeta_(padre, nombre) {
  var c = padre.getFoldersByName(nombre);
  return c.hasNext() ? c.next() : padre.createFolder(nombre);
}


/** Cada copia queda anotada en "registro-copias.txt", dentro de la carpeta (las últimas 400 líneas). */
function anotar_(carpeta, texto) {
  var linea = Utilities.formatDate(new Date(), ZONA, 'dd/MM/yyyy HH:mm') + '  ' + texto;
  var existentes = carpeta.getFilesByName('registro-copias.txt');
  if (existentes.hasNext()) {
    var f = existentes.next();
    var lineas = f.getBlob().getDataAsString('UTF-8').split(/\r?\n/).filter(String);
    lineas.push(linea);
    f.setContent(lineas.slice(-400).join('\r\n') + '\r\n');
  } else {
    carpeta.createFile('registro-copias.txt', linea + '\r\n', MimeType.PLAIN_TEXT);
  }
}


function avisar_(error) {
  try { anotar_(carpetaDeCopias_(), 'ERROR  ' + error.message); } catch (e) { /* sin registro */ }
  var cuerpo = 'Hoy no se pudo guardar la copia diaria de CENLAC en Google Drive.\n\n' +
               'Motivo: ' + error.message + '\n\n' +
               'Se vuelve a intentar mañana a la misma hora. Para probar ahora: abrir el proyecto ' +
               '"CENLAC copia diaria" en https://script.google.com, elegir la función probarAhora y apretar Ejecutar.\n';
  MailApp.sendEmail(Session.getEffectiveUser().getEmail(), 'CENLAC: no se pudo hacer la copia diaria', cuerpo);
}
