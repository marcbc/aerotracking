"""Lecturas del contador desde la zona privada de e-distribución.

No hay API oficial: el script entra en la web con un navegador sin pantalla
(Playwright), abre «Consultar contador», lee las exportaciones de las consultas
recurrentes (sin descargar ficheros) y añade a «Lecturas» las lecturas nuevas.

No programa ni borra consultas: eso sigue haciéndolo la tarea de Claude.
Avisa en el log si la última consulta termina en 3 días o menos.

Variables de entorno: EDIST_USER, EDIST_PASSWORD, EDIST_CUPS (opcional: si no se
indica, se usa el primer suministro de la cuenta), más las de sheets.py.

Privacidad: el log no muestra el CUPS, la dirección ni las lecturas. Las capturas de
depuración solo se guardan si DEBUG_CAPTURES=1 (el flujo solo lo activa en repos privados).
"""
import datetime as dt
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

import sheets

BASE = "https://zonaprivada.edistribucion.com/areaprivada"
CUPS_RE = re.compile(r"\bES\d{16}[A-Z0-9]{2,4}\b")
TZ = ZoneInfo("Europe/Madrid")
DEBUG = Path("debug")

FETCH_EXPORTS = """async (ids) => {
  const out = [];
  for (const id of ids) {
    try {
      const t = (await (await fetch('/areaprivada/WP_ContadorProgramadoToExcelVFP?id=' + id,
                                     {credentials: 'include'})).text()).trim();
      const d = new DOMParser().parseFromString(t, 'application/xml');
      for (const r of d.getElementsByTagName('Row')) {
        const c = [...r.getElementsByTagName('Data')].map(x => x.textContent.trim());
        if (c.length === 4 && /^\\d{2}\\/\\d{2}\\/\\d{4} \\d{2}:\\d{2}:\\d{2}$/.test(c[0])) out.push(c);
      }
    } catch (e) { /* consulta sin datos todavía */ }
  }
  return out;
}"""


class Step(Exception):
    """Fallo en un paso concreto; el mensaje no lleva datos personales."""


def dump(page, name):
    if os.environ.get("DEBUG_CAPTURES") != "1":
        return
    DEBUG.mkdir(exist_ok=True)
    page.screenshot(path=str(DEBUG / f"{name}.png"), full_page=True)
    (DEBUG / f"{name}.html").write_text(page.content(), encoding="utf-8")


def login(page):
    page.goto(f"{BASE}/s/login/?language=es", wait_until="networkidle")
    pwd = page.locator("input[type=password]").first
    pwd.wait_for(timeout=30000)
    user = page.locator(
        "input:not([type=hidden]):not([type=password]):not([type=checkbox]):not([type=radio])"
    ).first
    user.fill(os.environ["EDIST_USER"])
    pwd.fill(os.environ["EDIST_PASSWORD"])
    pwd.press("Enter")
    try:
        page.wait_for_url(lambda u: "/login" not in u, timeout=60000)
    except Exception:
        dump(page, "login")
        raise Step("no se pudo entrar (¿credenciales o captcha?)")


def open_meter_page(page):
    page.goto(f"{BASE}/s/wp-online-access", wait_until="networkidle")
    page.wait_for_timeout(3000)
    cups = os.environ.get("EDIST_CUPS")
    if not cups:
        found = CUPS_RE.findall(page.inner_text("body"))
        if not found:
            raise Step("no se encuentra ningún suministro en «Acceso en línea al contador»")
        cups = found[0]
    sheets.mask(cups)
    page.get_by_text(cups).first.click()
    page.get_by_role("button", name=re.compile(r"Consultar (comptador|contador)", re.I)).first.click()
    try:
        page.wait_for_url(re.compile("wp-reconnect-detail"), timeout=60000)
    except Exception:
        raise Step("no se abre la página del contador")
    page.wait_for_timeout(5000)
    # Lista inferior: pasar a «Consultes recurrents» / «Consultas recurrentes».
    for sel in page.locator("select").all():
        labels = sel.locator("option").all_inner_texts()
        match = next((l for l in labels if re.search(r"recurr", l, re.I)), None)
        if match:
            sel.select_option(label=match)
            break
    else:
        page.get_by_text(re.compile(r"Consult(es|as) recurrent", re.I)).last.click()
    page.wait_for_timeout(4000)


def main():
    sh = sheets.open_sheet()
    ws = sheets.tab(sh, "Lecturas")
    known = set(sheets.dates_in_column_a(ws))
    last = max(known) if known else dt.datetime(2000, 1, 1)
    # Se aceptan lecturas que falten de los últimos días (huecos que e-distribución
    # rellena tarde, o la hora repetida del cambio de hora de octubre), pero no
    # anteriores al inicio de la hoja: no se rellena historia antigua por sorpresa.
    since = max(min(known), last - dt.timedelta(days=7)) if known else last

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="es-ES", timezone_id="Europe/Madrid",
                                viewport={"width": 800, "height": 1100})
        try:
            login(page)
            open_meter_page(page)
            ids = sorted(set(re.findall(r"a6U[0-9A-Za-z]{15}", page.content())))
            text = page.inner_text("body")
            raw = page.evaluate(FETCH_EXPORTS, ids)
        except Exception:
            dump(page, "error")
            raise
        finally:
            browser.close()

    # Fechas de fin de las consultas recurrentes («CPP-123 - 3/12/2026_10/12/2026»)
    ends = [dt.datetime.strptime(m, "%d/%m/%Y").date()
            for m in re.findall(r"CPP-\d+ - \d{1,2}/\d{1,2}/\d{4}_(\d{1,2}/\d{1,2}/\d{4})", text)]
    today = dt.datetime.now(TZ).date()
    if not ends or (max(ends) - today).days <= 3:
        print("AVISO: la última consulta recurrente termina pronto o no hay ninguna; "
              "hay que programar otra")

    rows, seen = [], set()
    for fecha, kwh, kw, icp in raw:
        t = dt.datetime.strptime(fecha, "%d/%m/%Y %H:%M:%S")
        if t > since and t not in known and t not in seen:
            seen.add(t)
            rows.append((t, float(kwh), float(kw), icp))
    rows.sort()
    sheets.append(ws, [[sheets.sheet_date(t), kwh, kw, icp] for t, kwh, kw, icp in rows])
    late = sum(1 for r in rows if r[0] < last)
    if late:  # se han rellenado huecos: se reordena para que la hoja siga en orden
        sheets.sort_by_date(ws, "D")
    print(f"{len(rows)} lecturas nuevas añadidas ({late} rellenan huecos)")


if __name__ == "__main__":
    try:
        main()
    except Step as e:
        print("Error:", e, file=sys.stderr)
        sys.exit(1)
    except Exception as e:  # sin detalles: el mensaje podría incluir URLs o datos privados
        print("Error inesperado:", type(e).__name__, file=sys.stderr)
        sys.exit(1)
