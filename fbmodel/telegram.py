"""Telegram-ilmoitukset: uudet vedot, päivän katsaus ja virhehälytykset.

Sama tiedosto kaikissa malleissa (nhl-malli, jalkapallo-malli, cs2-malli). Viestit rakennetaan ajon lopussa
kirjoitetusta tila.json-tiedostosta, joten tämä ei riipu mallin sisäisestä koodista.

Asetukset (repo → Settings → Secrets and variables → Actions → New repository secret):
  TELEGRAM_TOKEN    botin token (@BotFather → /newbot)
  TELEGRAM_CHAT_ID  valinnainen. Jos puuttuu, keskustelu haetaan botin viimeisimmästä viestistä (lähetä botille
                    /start) ja tallennetaan data-haaraan (logs/telegram.json).

Vain standardikirjasto, jotta virhehälytys toimii, vaikka riippuvuuksien asennus epäonnistuisi.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

API = "https://api.telegram.org/bot{token}/{method}"
HELSINKI = ZoneInfo("Europe/Helsinki")
UTC = dt.timezone.utc
MAX_PITUUS = 3900               # Telegramin raja on 4096 merkkiä
HALYTYSVALI_H = 6               # sama virhe enintään kerran 6 tunnissa
SAILYTA_PV = 21
VIIKONPAIVAT = ["ma", "ti", "ke", "to", "pe", "la", "su"]


def e(x) -> str:
    return html.escape("" if x is None else str(x), quote=False)


def _aika(s) -> dt.datetime | None:
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def klo(s, paiva: bool = False) -> str:
    t = _aika(s)
    if t is None:
        return "?"
    h = t.astimezone(HELSINKI)
    return (f"{VIIKONPAIVAT[h.weekday()]} {h.day}.{h.month}. klo " if paiva else "") + h.strftime("%H.%M")


def _num(x, fmt: str) -> str:
    try:
        return format(float(x), fmt)
    except (TypeError, ValueError):
        return "–"


def _pros(x, desim: int = 1, etumerkki: bool = True) -> str:
    try:
        v = 100 * float(x)
    except (TypeError, ValueError):
        return "–"
    return (f"{v:+.{desim}f}" if etumerkki else f"{v:.{desim}f}").replace("-", "−") + " %"


def _u(x) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "–"
    return f"{v:+.2f} U".replace("-", "−")


# ------------------------------------------------------------------ kuljetus

class Telegram:
    def __init__(self, data_dir: Path, malli: str, loki=print, token: str | None = None, chat: str | None = None,
                 kutsu=None):
        self.data_dir = Path(data_dir)
        self.malli = malli
        self.loki = loki
        self.token = (os.environ.get("TELEGRAM_TOKEN", "") if token is None else token).strip()
        self._chat_env = (os.environ.get("TELEGRAM_CHAT_ID", "") if chat is None else chat).strip()
        self.polku = self.data_dir / "logs" / "telegram.json"
        self._kutsu_fn = kutsu or self._http
        self.virhe: str | None = None
        self.lahetetty = 0
        try:
            self.tila = json.loads(self.polku.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.tila = {}
        for k in ("lahetetyt", "halytykset", "kasitellyt_ajot"):
            self.tila.setdefault(k, {})

    @property
    def kaytossa(self) -> bool:
        return bool(self.token)

    def tallenna(self) -> None:
        raja = (dt.datetime.now(UTC) - dt.timedelta(days=SAILYTA_PV)).isoformat()
        for k in ("lahetetyt", "kasitellyt_ajot"):
            self.tila[k] = {a: t for a, t in self.tila[k].items() if str(t) >= raja}
        try:
            self.polku.parent.mkdir(parents=True, exist_ok=True)
            self.polku.write_text(json.dumps(self.tila, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as ex:
            self.loki(f"Telegram-tilan tallennus epäonnistui: {ex}")

    def _http(self, method: str, params: dict, timeout: float = 20.0) -> dict:
        data = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (list, dict)) else v)
                                       for k, v in params.items()}).encode()
        req = urllib.request.Request(API.format(token=self.token, method=method), data=data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as ex:
            try:
                js = json.loads(ex.read().decode("utf-8"))
            except ValueError:
                js = {}
            return {"ok": False, "error_code": ex.code, "description": js.get("description", str(ex))}

    def _kutsu(self, method: str, params: dict) -> dict:
        js = self._kutsu_fn(method, params)
        if not js.get("ok"):
            # tokenia ei koskaan näytetä lokissa
            raise RuntimeError(f"Telegram {method}: {js.get('error_code')} {js.get('description')}")
        return js

    def _bot_username(self) -> str | None:
        if self.tila.get("bot_username"):
            return str(self.tila["bot_username"])
        try:
            js = self._kutsu("getMe", {})
            u = (js.get("result") or {}).get("username")
            if u:
                self.tila["bot_username"] = u
                self.tallenna()
            return u
        except Exception:  # noqa: BLE001
            return None

    def chat_id(self) -> str | None:
        if self._chat_env:
            return self._chat_env
        # Haetaan aina viimeisin yksityisviesti. Muuten tallennettu chat_id jää voimaan eikä /start uudesta
        # keskustelusta vaihda kohdetta (esim. käyttäjä vaihtoi tiliä tai bottia).
        chats = []
        try:
            js = self._kutsu("getUpdates", {"limit": 100, "timeout": 0})
            for u in js.get("result", []):
                for k in ("message", "edited_message", "channel_post", "my_chat_member"):
                    m = u.get(k)
                    if isinstance(m, dict) and isinstance(m.get("chat"), dict):
                        chats.append((m["chat"].get("type") == "private", u.get("update_id", 0), m["chat"]))
        except Exception:  # noqa: BLE001
            chats = []
        if chats:
            chats.sort(key=lambda x: (x[0], x[1]))
            chat = chats[-1][2]
            uusi = str(chat["id"])
            vaihtui = uusi != str(self.tila.get("chat_id") or "")
            self.tila["chat_id"] = chat["id"]
            self.tila["chat_nimi"] = chat.get("username") or chat.get("title") or chat.get("first_name")
            self.tila["yhdistetty"] = dt.datetime.now(UTC).isoformat(timespec="seconds")
            if vaihtui:
                self.tallenna()
                bot = self._bot_username()
                nimi = f" (@{e(bot)})" if bot else ""
                self._laheta_osa(uusi, f"✅ <b>{e(self.malli)}-malli yhdistetty{nimi}.</b> Tänne tulevat uudet "
                                       "vedot heti kun malli kirjaa ne, päivän katsaus ja virhehälytykset.")
            return uusi
        if self.tila.get("chat_id"):
            return str(self.tila["chat_id"])
        self.virhe = "botti ei ole vielä saanut viestejä: lähetä botille Telegramissa /start"
        return None

    def _laheta_osa(self, chat: str, teksti: str) -> bool:
        params = {"chat_id": chat, "text": teksti, "parse_mode": "HTML", "disable_web_page_preview": "true"}
        try:
            self._kutsu("sendMessage", params)
        except RuntimeError as ex:
            if "400" not in str(ex):
                self.virhe = str(ex)
                return False
            # HTML-muotoilu hylättiin: sama viesti ilman muotoilua
            params.pop("parse_mode")
            params["text"] = html.unescape(re.sub(r"</?[a-z]+[^>]*>", "", teksti))
            try:
                self._kutsu("sendMessage", params)
            except Exception as ex2:  # noqa: BLE001
                self.virhe = str(ex2)
                return False
        except Exception as ex:  # noqa: BLE001
            self.virhe = f"{type(ex).__name__}: {ex}"
            return False
        self.lahetetty += 1
        return True

    def laheta(self, teksti: str) -> bool:
        if not self.kaytossa:
            return False
        chat = self.chat_id()
        if not chat:
            return False
        ok = True
        for osa in pilko(teksti):
            ok = self._laheta_osa(chat, osa) and ok
        return ok

    # -- kirjanpito
    def on_lahetetty(self, avain: str) -> bool:
        return avain in self.tila["lahetetyt"]

    def merkitse(self, avain: str) -> None:
        self.tila["lahetetyt"][avain] = dt.datetime.now(UTC).isoformat(timespec="seconds")


def pilko(teksti: str, n: int = MAX_PITUUS) -> list[str]:
    """Pitkä viesti osiin tyhjien rivien kohdalta (kortit pysyvät ehjinä)."""
    if len(teksti) <= n:
        return [teksti]
    osat, nyk = [], ""
    for kpl in teksti.split("\n\n"):
        if nyk and len(nyk) + 2 + len(kpl) > n:
            osat.append(nyk)
            nyk = kpl
        else:
            nyk = f"{nyk}\n\n{kpl}" if nyk else kpl
        while len(nyk) > n:
            osat.append(nyk[:n])
            nyk = nyk[n:]
    if nyk:
        osat.append(nyk)
    return osat


# ------------------------------------------------------------------ viestit

def vetokortti(k: dict, laji: str) -> str:
    """BettingsyndikaattiFI-tyylinen kortti tila.json-vetorivistä (sama rakenne kaikissa malleissa)."""
    rivit = [f"{laji} <b>{e(k.get('ottelu'))}</b> · {klo(k.get('alku'), paiva=True)}",
             f"🎯 {e(k.get('valinta'))}",
             f"💰 Kerroin <b>{_num(k.get('kerroin'), '.2f')}</b> (alin pelattava {_num(k.get('alin'), '.2f')})"
             f" · {e((k.get('kirja') or 'unibet').capitalize())}",
             f"📊 Panos {_num(k.get('panos_u'), 'g')}U · Mallin arvio <b>{e(k.get('arvio') or '–')}/10</b>"
             f" · EV {_pros(k.get('ev'))} · osuma {_pros(k.get('p'), 0, False)}",
             f"🏆 {e(k.get('sarja'))} · {e(k.get('markkina'))}"]
    peruste = perustelu(k)
    if peruste:
        rivit.append(f"🧠 {peruste}")
    if k.get("huom"):
        rivit.append(f"ℹ️ {e(k['huom'])}")
    return "\n".join(rivit)


def perustelu(k: dict) -> str:
    """Miksi veto: mallin todennäköisyys vs. vedonvälittäjän marginaaliton todennäköisyys (ja CS2:ssa
    Polymarket), sekä ero prosenttiyksikköinä."""
    osat = []
    try:
        pm = float(k["p_malli"]) if k.get("p_malli") is not None else None
    except (TypeError, ValueError):
        pm = None
    if pm is not None:
        osat.append(f"malli {_pros(pm, 0, False)}")
    if k.get("p_viite") is not None:
        osat.append(f"Polymarket {_pros(k['p_viite'], 0, False)}")
    if k.get("p_kirja") is not None:
        osat.append(f"{e((k.get('kirja') or 'unibet').capitalize())} {_pros(k['p_kirja'], 0, False)} (ilman marginaalia)")
    if not osat:
        return ""
    teksti = "Peruste: " + ", ".join(osat)
    try:
        ero = 100 * (float(k["p"]) - float(k["p_kirja"]))
        teksti += f" → yhdistetty arvio {_pros(k['p'], 0, False)}, " + f"{ero:+.0f}".replace("-", "−") + " %-yks. yli kertoimen"
    except (TypeError, ValueError, KeyError):
        pass
    return teksti


def _veto_avain(k: dict) -> str:
    return "veto|" + "|".join(str(k.get(x)) for x in ("ottelu", "alku", "markkina", "valinta", "kirjattu"))


def uudet_vedot(tg: Telegram, tila: dict, laji: str, nyt: dt.datetime) -> int:
    """Lähettää kirjatut vedot, joita ei ole vielä lähetetty ja joiden ottelu ei ole alkanut."""
    avoimet = ((tila.get("paperivedot") or {}).get("avoimet") or [])
    uudet = []
    for k in avoimet:
        alku = _aika(k.get("alku"))
        if alku is None or alku <= nyt or tg.on_lahetetty(_veto_avain(k)):
            continue
        uudet.append(k)
    if not uudet:
        return 0
    uudet.sort(key=lambda k: (-(k.get("arvio") or 0), str(k.get("alku"))))
    otsikko = (f"🆕 <b>{e(tila.get('nimi') or tg.malli)} · {'uusi veto' if len(uudet) == 1 else f'{len(uudet)} uutta vetoa'}"
               f"</b> (paperi, malli {e(tila.get('versio'))})")
    loppu = f'<a href="{e(tila["raportti_url"])}">Raportti</a>' if tila.get("raportti_url") else ""
    teksti = "\n\n".join([otsikko, *(vetokortti(k, laji) for k in uudet), loppu]).strip()
    if tg.laheta(teksti):
        for k in uudet:
            tg.merkitse(_veto_avain(k))
        return len(uudet)
    return 0


def _ratkaistu_rivi(k: dict) -> str:
    merkki = {"win": "✅", "loss": "❌", "push": "↩️", "void": "↩️"}.get(str(k.get("tulos")), "▫️")
    return (f"{merkki} {e(k.get('ottelu'))} · {e(k.get('valinta'))} @ {_num(k.get('kerroin'), '.2f')}"
            f" → {_u(k.get('tulos_u'))}" + (f" · CLV {_pros(k.get('clv'))}" if k.get("clv") is not None else ""))


def katsaus(tila: dict, laji: str, nyt: dt.datetime, lisa: list[str] | None = None) -> str:
    """Päivän katsaus: eilen ratkaistut, kirjanpito, avoimet, päivän ottelut ja ajojen kunto."""
    nimi = tila.get("nimi") or tila.get("malli") or "Malli"
    h = nyt.astimezone(HELSINKI)
    out = [f"{laji} <b>{e(nimi)} · päivän katsaus {VIIKONPAIVAT[h.weekday()]} {h.day}.{h.month}.</b>"]
    pv = tila.get("paperivedot") or {}
    yht = pv.get("yhteenveto") or {}
    raja = nyt - dt.timedelta(hours=36)
    eilen = [k for k in (pv.get("ratkaistut") or []) if (_aika(k.get("alku")) or nyt) >= raja]
    if eilen:
        tulos = sum(float(k.get("tulos_u") or 0) for k in eilen)
        v = sum(1 for k in eilen if k.get("tulos") == "win")
        t = sum(1 for k in eilen if k.get("tulos") == "loss")
        out.append(f"📒 <b>Ratkaistut (36 h): {v}–{t}, {_u(tulos)}</b>\n" + "\n".join(_ratkaistu_rivi(k) for k in eilen[:12]))
    else:
        out.append("📒 Ei ratkaistuja vetoja viimeisen 36 tunnin ajalta.")
    if yht.get("ratkaistu"):
        out.append(f"📈 Malli {e(pv.get('versio'))} yhteensä: {yht.get('ratkaistu')} ratkaistua"
                   + (f", {yht['voitot']} voittoa" if yht.get("voitot") is not None else "")
                   + f", tulos {_u(yht.get('tulos_u'))}, ROI {_pros(yht.get('roi'))}"
                   + (f" · CLV ka. {_pros(yht.get('clv_ka'))} (n={yht.get('clv_n')})" if yht.get("clv_ka") is not None else ""))
    elif yht.get("kirjattu"):
        out.append(f"📈 Malli {e(pv.get('versio'))}: {yht.get('kirjattu')} kirjattua vetoa, ei vielä ratkaistuja"
                   + (f" · CLV ka. {_pros(yht.get('clv_ka'))} (n={yht.get('clv_n')})" if yht.get("clv_ka") is not None else ""))
    avoimet = [k for k in (pv.get("avoimet") or []) if (_aika(k.get("alku")) or nyt) > nyt]
    if avoimet:
        out.append(f"🎯 Avoimet vedot ({len(avoimet)}): " + ", ".join(
            f"{e(k.get('ottelu'))} {klo(k.get('alku'))}" for k in avoimet[:8]) + (" …" if len(avoimet) > 8 else ""))
    ott = [o for o in (tila.get("ottelut") or []) if (_aika(o.get("alku")) or nyt) > nyt]
    paivan = [o for o in ott if (_aika(o.get("alku")) or nyt) <= nyt + dt.timedelta(hours=24)]
    if paivan:
        ajat = sorted(_aika(o["alku"]) for o in paivan)
        out.append(f"📅 Seuraavan 24 h ottelut: {len(paivan)} (ensimmäinen {klo(ajat[0].isoformat())}, "
                   f"viimeinen {klo(ajat[-1].isoformat())})")
    else:
        out.append("📅 Ei mallin otteluita seuraavan 24 tunnin aikana.")
    hist = [r for r in (tila.get("ajohistoria") or []) if (_aika(r.get("luotu")) or raja) >= nyt - dt.timedelta(hours=24)]
    if hist:
        ok = sum(1 for r in hist if r.get("tulos") == "success")
        virhe = [r for r in hist if r.get("tulos") not in ("success", None, "skipped", "cancelled")]
        peruttu = sum(1 for r in hist if r.get("tulos") == "cancelled")
        out.append(f"⚙️ Ajot 24 h: {ok} onnistui" + (f", {len(virhe)} epäonnistui" if virhe else "")
                   + (f", {peruttu} peruttu" if peruttu else ""))
    rivi = arviointirivi(tila)
    if rivi:
        out.append(rivi)
    for r in lisa or []:
        out.append(r)
    if tila.get("raportti_url"):
        out.append(f'<a href="{e(tila["raportti_url"])}">Uusin raportti</a>')
    return "\n\n".join(out)


def _halytys_avain(ajo: dict, virheet: list[dict]) -> str:
    v = ";".join(f"{x.get('nimi')}:{str(x.get('viesti') or '')[:60]}" for x in virheet)
    return f"{ajo.get('tyonkulku')}|{v}"


def halytykset(tg: Telegram, tila: dict, nyt: dt.datetime) -> None:
    """Epäonnistuneet vaiheet Telegramiin (sama virhe enintään kerran 6 tunnissa) ja kuittaus, kun sama
    työnkulku toimii taas."""
    ajo = tila.get("ajo") or {}
    virheet = [v for v in (tila.get("vaiheet") or []) if v.get("tila") == "virhe"]
    tk = ajo.get("tyonkulku") or "?"
    nimi = tila.get("nimi") or tg.malli
    if virheet and ajo.get("run_id") is not None:
        # työnkulun oma hälytysaskel ohittaa tämän ajon (malli käsitteli virheen jo itse)
        tg.tila["kasitellyt_ajot"][str(ajo["run_id"])] = nyt.isoformat(timespec="seconds")
    if not virheet:
        auki = [a for a, v in tg.tila["halytykset"].items() if a.startswith(f"{tk}|") and v.get("auki")]
        if auki:
            if tg.laheta(f"✅ <b>{e(nimi)} · {e(tk)} toimii taas</b> ({klo(nyt.isoformat(), paiva=True)})"):
                for a in auki:
                    tg.tila["halytykset"][a]["auki"] = False
        return
    avain = _halytys_avain(ajo, virheet)
    ed = tg.tila["halytykset"].get(avain) or {}
    viimeksi = _aika(ed.get("lahetetty"))
    if viimeksi and nyt - viimeksi < dt.timedelta(hours=HALYTYSVALI_H):
        ed["toistoja"] = int(ed.get("toistoja", 0)) + 1
        tg.tila["halytykset"][avain] = ed
        return
    rivit = [f"⚠️ <b>{e(nimi)} · {e(tk)} epäonnistui</b> ({klo(nyt.isoformat(), paiva=True)})"]
    for v in virheet[:5]:
        rivit.append(f"• {e(v.get('nimi'))}: {e(str(v.get('viesti') or '')[:200])}")
    if ed.get("toistoja"):
        rivit.append(f"Sama virhe toistunut {ed['toistoja']} kertaa edellisen hälytyksen jälkeen.")
    if ajo.get("url"):
        rivit.append(f'<a href="{e(ajo["url"])}">Ajon loki</a>')
    if tg.laheta("\n".join(rivit)):
        tg.tila["halytykset"][avain] = {"lahetetty": nyt.isoformat(timespec="seconds"), "toistoja": 0, "auki": True}


def ilmoita(data_dir: Path, malli: str, laji: str, paivan_katsaus: bool = False, lisa: list[str] | None = None,
            nyt: dt.datetime | None = None, loki=print, tg: Telegram | None = None) -> dict:
    """Ajon lopussa: lukee tila.json-tiedoston ja lähettää uudet vedot, hälytykset ja (aamuajossa) päivän
    katsauksen. Kirjaa Telegramin tilan tila.json-tiedostoon ohjauspaneelia varten. Ei koskaan kaada ajoa."""
    nyt = (nyt or dt.datetime.now(UTC)).astimezone(UTC)
    data_dir = Path(data_dir)
    tg = tg or Telegram(data_dir, malli, loki=loki)
    tulos = {"kaytossa": tg.kaytossa, "keskustelu": None, "lahetetty": 0, "virhe": None}
    try:
        tila_polku = data_dir / "tila.json"
        tila = json.loads(tila_polku.read_text(encoding="utf-8")) if tila_polku.exists() else {}
    except (OSError, ValueError):
        tila = {}
    if not tg.kaytossa:
        tulos["virhe"] = "TELEGRAM_TOKEN puuttuu (repon Actions-salaisuus)"
        _kirjaa(data_dir, tila, tulos)
        return tulos
    oma = os.environ.get("GITHUB_RUN_ID")
    if oma and str((tila.get("ajo") or {}).get("run_id")) != oma:
        # tila.json jäi edellisen ajon versioon (tilan kirjoitus epäonnistui): ei vanhoja tietoja Telegramiin;
        # työnkulun hälytysaskel kertoo kaatuneesta ajosta
        tulos["virhe"] = "tila.json ei päivittynyt tässä ajossa"
        return tulos
    try:
        tg.chat_id()   # keskustelu talteen heti (getUpdates säilyttää /start-viestin vain vuorokauden)
        uudet_vedot(tg, tila, laji, nyt)
        hylatyt(tg, tila, laji, nyt)
        halytykset(tg, tila, nyt)
        avain = f"katsaus|{nyt.astimezone(HELSINKI).date().isoformat()}"
        if paivan_katsaus and not tg.on_lahetetty(avain):
            if tg.laheta(katsaus(tila, laji, nyt, lisa)):
                tg.merkitse(avain)
        if paivan_katsaus:
            vuosi, viikko, _ = nyt.astimezone(HELSINKI).isocalendar()
            vk = f"viikko|{vuosi}-W{viikko:02d}"
            eka = not any(str(a).startswith("viikko|") for a in tg.tila["lahetetyt"])
            if (eka or nyt.astimezone(HELSINKI).weekday() == 0) and not tg.on_lahetetty(vk):
                teksti = viikkoraportti(tila, nyt)
                if teksti and tg.laheta(teksti):
                    tg.merkitse(vk)
    except Exception as ex:  # noqa: BLE001
        tg.virhe = f"{type(ex).__name__}: {ex}"
    tg.tallenna()
    tulos.update({"keskustelu": bool(tg.tila.get("chat_id") or tg._chat_env), "lahetetty": tg.lahetetty,
                  "virhe": tg.virhe})
    if tg.virhe:
        loki(f"Telegram: {tg.virhe}")
    elif tg.lahetetty:
        loki(f"Telegram: {tg.lahetetty} viestiä lähetetty")
    _kirjaa(data_dir, tila, tulos)
    return tulos


def _kirjaa(data_dir: Path, tila: dict, tulos: dict) -> None:
    if not tila:
        return
    tila["telegram"] = tulos
    try:
        (Path(data_dir) / "tila.json").write_text(json.dumps(tila, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def tyonkulun_halytys(data_dir: Path, malli: str, workflow: str, run_id: str | None, url: str | None,
                      nyt: dt.datetime | None = None, tg: Telegram | None = None) -> bool:
    """Työnkulun viimeinen askel (if: failure()): jos malli itse ei ehtinyt käsitellä ajoa (esim. asennus tai
    datan haku kaatui), lähetetään yleinen hälytys. Palauttaa True, jos viesti lähti."""
    nyt = (nyt or dt.datetime.now(UTC)).astimezone(UTC)
    tg = tg or Telegram(Path(data_dir), malli)
    if not tg.kaytossa or (run_id and str(run_id) in tg.tila["kasitellyt_ajot"]):
        return False
    rivit = [f"⚠️ <b>{e(malli)} · {e(workflow)} epäonnistui</b> ({klo(nyt.isoformat(), paiva=True)})",
             "Ajo kaatui ennen kuin malli ehti kirjata tilansa (esim. asennus, datan haku tai julkaisu)."]
    if url:
        rivit.append(f'<a href="{e(url)}">Ajon loki</a>')
    ok = tg.laheta("\n".join(rivit))
    if run_id:
        tg.tila["kasitellyt_ajot"][str(run_id)] = nyt.isoformat(timespec="seconds")
    tg.tallenna()
    return ok


# ------------------------------------------------------------------ arviointi (arviointi.py)

def _vetorivi(d: dict | None) -> str:
    """Vetotilasto yhdelle riville: kirjatut, ratkaistut, tulos, ROI ja CLV."""
    if not d or not d.get("kirjattu"):
        return "ei kirjattuja"
    s = f"{d['kirjattu']} kirjattu"
    if d.get("ratkaistu"):
        s += (f", {d['ratkaistu']} ratkaistu ({d.get('voitot', 0)}–{d.get('tappiot', 0)}), {_u(d.get('tulos_u'))}, "
              f"ROI {_pros(d.get('roi'))}")
    for col, kirja in (("clv_pin", "Pinnacle"), ("clv_pm", "Polymarket"), ("clv", "Unibet")):
        if d.get(f"{col}_n"):
            s += (f" · CLV {kirja} {_pros(d.get(f'{col}_ka'))} (n={d[f'{col}_n']}, "
                  f"{_pros(d.get(f'{col}_pos'), 0, False)} positiivisia)")
    return s


def arviointirivi(tila: dict) -> str | None:
    """Päivän katsaukseen yksi rivi varjovedoista (7 pv)."""
    a = tila.get("arviointi") or {}
    v = (a.get("varjovedot") or {}).get("7pv") or {}
    if not v.get("kirjattu"):
        return None
    return f"🧪 Varjovedot 7 pv (seuranta, ei vetoja): {e(_vetorivi(v))}"


def viikkoraportti(tila: dict, nyt: dt.datetime) -> str | None:
    """Viikkoraportti: vedot, varjovedot, linjaliiketesti, ennustetarkkuus ja tulkinta (tila.json: arviointi)."""
    a = tila.get("arviointi")
    if not a:
        return None
    nimi = tila.get("nimi") or "Malli"
    vk = nyt.astimezone(HELSINKI).isocalendar()[1]
    out = [f"📊 <b>{e(nimi)} · viikkoraportti vko {vk}</b> (malli {e(a.get('versio'))})"]
    v = a.get("vedot") or {}
    out.append(f"🎯 <b>Vedot</b>\n7 pv: {e(_vetorivi(v.get('7pv')))}\nKaikki: {e(_vetorivi(v.get('kaikki')))}")
    w = a.get("varjovedot") or {}
    out.append("🧪 <b>Varjovedot</b> (arvio 4–6, vain seurantaan)\n"
               f"7 pv: {e(_vetorivi(w.get('7pv')))}\nKaikki: {e(_vetorivi(w.get('kaikki')))}")
    ll = (a.get("linjaliike") or {}).get("7pv") or {}
    rivit = []
    for ryhma, x in ll.items():
        if x.get("n_iso") and x.get("kohti_pp") is not None:
            pp = f"{x['kohti_pp']:+.2f}".replace("-", "−")
            osuus = f", {_pros(x['osuus'], 0, False)} liikkeistä mallin suuntaan" if x.get("osuus") is not None else ""
            rivit.append(f"{ryhma}: {pp} pp (n={x['n_iso']}{osuus})")
    if rivit:
        out.append("📈 <b>Linjaliiketesti 7 pv</b> (kun malli eroaa kirjasta yli 3 pp: paljonko sulkuhinta liikkui "
                   "mallin suuntaan)\n" + "\n".join(e(r) for r in rivit[:7]))
    t = a.get("tarkkuus") or {}
    if t:
        rivit = []
        for m, x in t.items():
            sulku = f" · sulku {x['sulku']:.3f}" if x.get("sulku") is not None else ""
            pin = (f" · Pinnacle {x['pinnacle']:.3f} (malli samoissa otteluissa {x['malli_pin_otos']:.3f})"
                   if x.get("pinnacle") is not None else "")
            rivit.append(f"{m}: malli {x['malli']:.3f} · yhdistelmä {x['yhdistelma']:.3f} · Unibet {x['kirja']:.3f}"
                         f"{sulku}{pin} (n={x['n']})")
        out.append("🎯 <b>Ennustetarkkuus 7 pv</b> (log loss, pienempi on parempi)\n" + "\n".join(e(r) for r in rivit))
    if a.get("tulkinta"):
        out.append(f"💡 {e(a['tulkinta'])}")
    return "\n\n".join(out)


# ------------------------------------------------------------------ hylätyt kohteet (käyttäjän pyyntö 6.12.)

def _hylatty_avain(k: dict) -> str:
    return "hylatty|" + "|".join(str(k.get(x)) for x in ("ottelu", "alku", "markkina", "valinta"))


def hylatty_kortti(k: dict, laji: str) -> str:
    rivit = [f"{laji} <b>{e(k.get('ottelu'))}</b> · {klo(k.get('alku'), paiva=True)}",
             f"🎯 {e(k.get('valinta'))} @ {_num(k.get('kerroin'), '.2f')} · {e(k.get('markkina'))}",
             f"📊 Arvio <b>{e(k.get('arvio') or '–')}/10</b> · EV {_pros(k.get('ev'))} · osuma {_pros(k.get('p'), 0, False)}"]
    peruste = perustelu(k)
    if peruste:
        rivit.append(f"🧠 {peruste}")
    for s in (k.get("syyt") or [])[:5]:
        rivit.append(f"❌ {e(s)}")
    return "\n".join(rivit)


def hylatyt(tg: Telegram, tila: dict, laji: str, nyt: dt.datetime) -> int:
    """Kohteet, joista malli pitää, mutta jotka eivät täytä vetosääntöjä, syineen. Kukin kerran per ottelu."""
    uudet = []
    for k in tila.get("hylatyt") or []:
        alku = _aika(k.get("alku"))
        if alku is None or alku <= nyt or tg.on_lahetetty(_hylatty_avain(k)):
            continue
        uudet.append(k)
    if not uudet:
        return 0
    otsikko = (f"🚫 <b>{e(tila.get('nimi') or tg.malli)} · {len(uudet)} kohdetta, jotka eivät kelvanneet</b>\n"
               "EI VETOJA: malli pitää näistä, mutta säännöt eivät täyty. Syyt alla.")
    teksti = "\n\n".join([otsikko, *(hylatty_kortti(k, laji) for k in uudet)])
    if tg.laheta(teksti):
        for k in uudet:
            tg.merkitse(_hylatty_avain(k))
        return len(uudet)
    return 0
