/**
 * Malliajastin (Google Apps Script)
 *
 * Käynnistää jalkapallo-, NHL- ja CS2-mallin GitHub-ajot aikataulussa. GitHub ei aja ajastuksia luotettavasti
 * yksityisissä Free-repoissa, joten tämä skripti kutsuu workflow_dispatch-rajapintaa viiden minuutin välein
 * tarkistaen, onko jokin ajo erääntynyt.
 *
 * Aikataulu luetaan repon jalkapallo-malli tiedostosta config/ajastus.json (UTC, cron-muoto). Muutos tiedostoon
 * tulee voimaan tunnin sisällä ilman muutoksia tähän skriptiin.
 *
 * Token: Projektin asetukset → Skriptin ominaisuudet → GITHUB_TOKEN. Hienojakoinen GitHub-token, vain repot
 * jalkapallo-malli, nhl-malli ja cs2-malli; oikeudet Actions: Read and write ja Contents: Read.
 *
 * Asennus: aja funktio asennus() kerran. Tarkistus: aja tarkista().
 */
var OWNER = 'vappuplays-bit';
var CONFIG_REPO = 'jalkapallo-malli';
var CONFIG_PATH = 'config/ajastus.json';
var MAX_CATCHUP_MIN = 20;  // katkon jälkeen käynnistetään vain viimeisen 20 min aikana erääntyneet ajot

function asennus() {
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('tick').timeBased().everyMinutes(5).create();
  PropertiesService.getScriptProperties().setProperty('LAST_TICK_MIN', String(Math.floor(Date.now() / 60000)));
  return tarkista();
}

function tarkista() {
  var cfg = lueAsetukset_(true);
  var token = token_();
  var rivit = cfg.ajot.map(function (a) {
    var r = gh_('get', '/repos/' + OWNER + '/' + a.repo + '/actions/workflows/' + a.workflow, token);
    var tila = r.getResponseCode() === 200 ? JSON.parse(r.getContentText()).state : 'HTTP ' + r.getResponseCode();
    return a.repo + '/' + a.workflow + ': ' + tila + ' (' + a.cron.join(' | ') + ')';
  });
  var trig = ScriptApp.getProjectTriggers().length;
  rivit.push('ajastimia: ' + trig);
  console.log(rivit.join('\n'));
  return rivit.join('\n');
}

function tick() {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) return;
  try {
    var props = PropertiesService.getScriptProperties();
    var now = Math.floor(Date.now() / 60000);
    var last = Number(props.getProperty('LAST_TICK_MIN')) || (now - 5);
    if (now - last > MAX_CATCHUP_MIN) last = now - MAX_CATCHUP_MIN;
    if (now <= last) return;
    var cfg = lueAsetukset_(false);
    var token = token_();
    var tulos = [];
    cfg.ajot.forEach(function (a) {
      if (!eraantyi_(a.cron, last, now)) return;
      var r = gh_('post', '/repos/' + OWNER + '/' + a.repo + '/actions/workflows/' + a.workflow + '/dispatches',
                  token, {ref: a.ref || 'main'});
      tulos.push(a.repo + '/' + a.workflow + ' → ' + r.getResponseCode());
      if (r.getResponseCode() !== 204) {
        props.setProperty('VIIMEISIN_VIRHE', new Date().toISOString() + ' ' + a.repo + '/' + a.workflow + ' ' +
                          r.getResponseCode() + ' ' + r.getContentText().slice(0, 200));
      }
    });
    props.setProperty('LAST_TICK_MIN', String(now));
    if (tulos.length) console.log(tulos.join(', '));
  } finally {
    lock.releaseLock();
  }
}

/** Erääntyikö jokin cron-lausekkeista minuuttivälillä (last, now]? */
function eraantyi_(crons, last, now) {
  for (var m = last + 1; m <= now; m++) {
    var d = new Date(m * 60000);
    for (var i = 0; i < crons.length; i++) {
      if (cronMatch_(crons[i], d)) return true;
    }
  }
  return false;
}

function cronMatch_(expr, d) {
  var f = String(expr).trim().split(/\s+/);
  if (f.length !== 5) throw new Error('cron-lausekkeessa pitää olla 5 kenttää: ' + expr);
  return kentta_(f[0], d.getUTCMinutes(), 0, 59, false) && kentta_(f[1], d.getUTCHours(), 0, 23, false) &&
         kentta_(f[2], d.getUTCDate(), 1, 31, false) && kentta_(f[3], d.getUTCMonth() + 1, 1, 12, false) &&
         kentta_(f[4], d.getUTCDay(), 0, 7, true);
}

function kentta_(field, value, lo, hi, dow) {
  if (field === '*') return true;
  var osat = field.split(',');
  for (var i = 0; i < osat.length; i++) {
    var p = osat[i], step = 1, a, b;
    if (p.indexOf('/') >= 0) { step = parseInt(p.split('/')[1], 10); p = p.split('/')[0]; }
    if (p === '*') { a = lo; b = hi; }
    else if (p.indexOf('-') >= 0) { a = parseInt(p.split('-')[0], 10); b = parseInt(p.split('-')[1], 10); }
    else { a = parseInt(p, 10); b = step > 1 ? hi : a; }
    for (var v = a; v <= b; v += step) {
      if (v === value || (dow && v === 7 && value === 0)) return true;
    }
  }
  return false;
}

function lueAsetukset_(pakota) {
  var cache = CacheService.getScriptCache();
  var props = PropertiesService.getScriptProperties();
  var raw = pakota ? null : cache.get('cfg');
  if (!raw) {
    try {
      var r = gh_('get', '/repos/' + OWNER + '/' + CONFIG_REPO + '/contents/' + CONFIG_PATH, token_(), null,
                  'application/vnd.github.raw+json');
      if (r.getResponseCode() !== 200) throw new Error('HTTP ' + r.getResponseCode());
      raw = r.getContentText();
      JSON.parse(raw);
      cache.put('cfg', raw, 3600);
      props.setProperty('CFG_VARMUUSKOPIO', raw);
    } catch (e) {
      raw = props.getProperty('CFG_VARMUUSKOPIO');
      if (!raw) throw new Error('Aikataulun haku epäonnistui eikä varmuuskopiota ole: ' + e);
    }
  }
  return JSON.parse(raw);
}

function token_() {
  var t = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!t) throw new Error('GITHUB_TOKEN puuttuu (Projektin asetukset → Skriptin ominaisuudet)');
  return t.trim();
}

function gh_(method, path, token, body, accept) {
  var opt = {
    method: method,
    headers: {
      'Authorization': 'Bearer ' + token,
      'Accept': accept || 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28'
    },
    muteHttpExceptions: true
  };
  if (body) { opt.contentType = 'application/json'; opt.payload = JSON.stringify(body); }
  return UrlFetchApp.fetch('https://api.github.com' + path, opt);
}

/** Käsin ajettava testi: käynnistää jalkapallomallin pregame-ajon heti. */
function testi() {
  var r = gh_('post', '/repos/' + OWNER + '/jalkapallo-malli/actions/workflows/pregame.yml/dispatches', token_(),
              {ref: 'main'});
  console.log('jalkapallo-malli/pregame.yml → ' + r.getResponseCode() + (r.getResponseCode() === 204 ? ' (ok)' : ' ' + r.getContentText()));
}
