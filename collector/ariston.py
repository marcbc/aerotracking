"""Lectura de la bomba de calor Ariston Nimbus (Ariston NET) — SOLO LECTURA.

Cada ejecución:
  1. añade una fila a «Registro Nimbus» (ida, depósito, zonas…);
  2. añade una fila a «Ajustes Nimbus» si los ajustes han cambiado o si aún no hay
     ninguna de hoy;
  3. actualiza «Nimbus» con los kWh diarios (calefacción / ACS) de los días completos.

Variables de entorno: ARISTON_USER, ARISTON_PASSWORD, ARISTON_GATEWAY (opcional: si no
se indica, se usa la primera instalación de la cuenta), más las de sheets.py.
Nunca escribe nada en la Nimbus. El log no muestra datos de la instalación ni lecturas.
"""
import datetime as dt
import os
import sys
import time
from zoneinfo import ZoneInfo

import requests

import sheets

API = "https://www.ariston-net.remotethermo.com/api/v2/"
TZ = ZoneInfo("Europe/Madrid")


def check(r, what="Ariston NET"):
    """Como raise_for_status, pero sin la URL (lleva el id de la instalación)."""
    if r.status_code >= 400:
        raise RuntimeError(f"{what}: Ariston NET respondió {r.status_code}")

SAMPLE_ITEMS = ["ChFlowTemp", "ChFlowSetpointTemp", "IsHeatingPumpOn", "OutsideTemp",
                "DhwStorageTemperature"]
ZONE_SAMPLE_ITEMS = ["ZoneHeatRequest", "ZoneMeasuredTemp", "ZoneDesiredTemp"]
SETTINGS_ITEMS = ["DhwMode", "DhwTimeProgComfortTemp", "DhwTimeProgEconomyTemp", "IsQuite",
                  "PlantMode"]
ZONE_SETTINGS_ITEMS = ["ZoneComfortTemp", "ZoneEconomyTemp"]
# Ida de calefacción: se leen aparte (ver Ariston.flow_settings) para que, si la unidad
# no los admite, el resto de la lectura no falle.
FLOW_ITEMS = ["AutomaticThermoregulation"]
ZONE_FLOW_ITEMS = ["HeatingFlowTemp", "HeatingFlowOffset"]
ZONE_NAMES = {1: "día", 2: "noche"}


# Modo general de la instalación («PlantMode» de Ariston NET). Se traduce el número
# para no depender del idioma de la cuenta; si llega un valor desconocido se guarda
# el texto que dé Ariston (o el número).
PLANT_MODES = {0: "Solo ACS", 1: "Calefacción + ACS", 2: "Solo calefacción",
               3: "Refrigeración + ACS", 4: "Solo refrigeración", 5: "Apagado",
               6: "Vacaciones"}


def plant_mode(v):
    val = v.get("PlantMode")
    try:
        return PLANT_MODES[int(val)]
    except (TypeError, ValueError, KeyError):
        return v.get("PlantMode_txt", val)


class Ariston:
    def __init__(self, user, password):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "RestSharp/106.11.7.0"
        r = self.s.post(API + "accounts/login", timeout=30, json={
            "usr": user, "pwd": password, "imp": False, "notTrack": True,
            "appInfo": {"os": 2, "appVer": "5.6.7772.40151", "appId": "com.remotethermo.aristonnet"},
        })
        if r.status_code == 404:  # Ariston responde 404 vacío si usuario/contraseña no valen
            raise RuntimeError("Ariston NET rechaza el usuario o la contraseña")
        check(r)
        token = r.json()["token"]
        sheets.mask(token)
        self.s.headers["ar.authToken"] = token
        # Instalación: la de ARISTON_GATEWAY o, si no se indica, la primera de la cuenta.
        self.gw = os.environ.get("ARISTON_GATEWAY") or self.get("remote/plants")[0]["gw"]
        sheets.mask(self.gw)
        self.features = self.get(f"remote/plants/{self.gw}/features")

    def request(self, method, path, what, **kw):
        """Petición con hasta 3 intentos: Ariston devuelve a veces 5xx pasajeros
        (p. ej. si la pasarela de casa tarda en responder)."""
        for attempt in range(3):
            try:
                r = self.s.request(method, API + path, timeout=45, **kw)
                if r.status_code < 500:
                    break
            except requests.RequestException:
                if attempt == 2:
                    raise
            time.sleep((5, 15, 0)[attempt])
        check(r, what)
        return r.json()

    def get(self, path, what="Ariston NET"):
        return self.request("GET", path, what)

    def items(self, plant_items, zone_items):
        body = {
            "useCache": False,
            "items": [{"id": i, "zn": 0} for i in plant_items]
                     + [{"id": i, "zn": z} for z in (1, 2) for i in zone_items],
            "features": self.features,
        }
        data = self.request("POST", f"remote/dataItems/{self.gw}/get?umsys=si", "lectura de datos",
                            json=body)
        out = {}
        for it in data["items"]:
            key = it["id"] + (f"_{it['zone']}" if it.get("zone") else "")
            val = it["value"]
            if it.get("optTexts") and it.get("options") and val in it["options"]:
                out[key + "_txt"] = it["optTexts"][it["options"].index(val)]
            out[key] = val
            # Rango que admite la unidad (solo lectura: no se usa para escribir nada).
            if any(it.get(k) is not None for k in ("min", "max", "step")):
                out[key + "_range"] = (it.get("min"), it.get("max"), it.get("step"))
        return out

    def flow_settings(self):
        """Ida de calefacción por zona, offset y termorregulación automática, con sus
        rangos. Solo lectura. Si Ariston rechaza la petición, devuelve {} y las
        columnas quedan vacías."""
        try:
            return self.items(FLOW_ITEMS, ZONE_FLOW_ITEMS)
        except Exception as e:
            print("Ajustes de ida no disponibles:", describe(e), file=sys.stderr, flush=True)
            return {}

    def comfort_slots(self, prog):
        """Franjas de confort «hh:mm–hh:mm» de un programa horario (ChZn1, ChZn2, Dhw)."""
        plans = self.get(f"remote/timeProgs/{self.gw}/{prog}?umsys=si", "programas horarios")[prog]["plans"]
        names = "DLMXJVS"  # 0=domingo … 6=sábado
        hm = lambda m: f"{m // 60:02d}:{m % 60:02d}"
        parts = []
        for pl in plans:
            sl = pl["slices"]
            txt = ", ".join(f"{hm(x['from'])}–{hm(sl[i + 1]['from'] if i + 1 < len(sl) else 1440)}"
                            for i, x in enumerate(sl) if x["temp"] == 1) or "—"
            days = sorted(pl["days"], key=lambda d: (d + 6) % 7)
            parts.append((days, txt))
        if len(parts) == 1:
            return parts[0][1]
        return "; ".join("".join(names[d] for d in days) + ": " + txt for days, txt in parts)

    def daily_kwh(self):
        """[(fecha, kWh calefacción, kWh ACS)] de los últimos 31 días; el último es hoy."""
        seq = self.get(f"remote/reports/{self.gw}/consSequencesApi8?usages=Ch%2CDhw&hasSlp=false",
                       "consumos diarios")
        ch = next(x["v"] for x in seq if x["k"] == 1 and x["p"] == 3)
        dhw = next(x["v"] for x in seq if x["k"] == 2 and x["p"] == 3)
        today = dt.datetime.now(TZ).date()
        n = len(ch)
        return [(today - dt.timedelta(days=n - 1 - i), round(ch[i], 3), round(dhw[i], 3))
                for i in range(n)]


def yn(v):
    return "Sí" if v == 1 else "No"


def num(x):
    """47.0 → 47; deja los decimales si los hay."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return x
    return int(f) if f.is_integer() else f


def flow_columns(f):
    """Columnas Q–V de «Ajustes Nimbus»: termorregulación automática, ida y offset de
    cada zona, y un texto con los rangos que admite la unidad."""
    thermo = f.get("AutomaticThermoregulation")
    thermo = "" if thermo is None else yn(num(thermo))
    cols = [thermo]
    for z in (1, 2):
        cols += [num(f.get(f"HeatingFlowTemp_{z}", "")), num(f.get(f"HeatingFlowOffset_{z}", ""))]
    ranges = []
    for z in (1, 2):
        for item, label in (("HeatingFlowTemp", "Ida"), ("HeatingFlowOffset", "Offset")):
            r = f.get(f"{item}_{z}_range")
            if r:
                lo, hi, step = (num(x) if x is not None else "?" for x in r)
                ranges.append(f"{label} {ZONE_NAMES[z]} {lo}–{hi} (paso {step})")
    return cols + ["; ".join(ranges)]


def registro(sh, now, v):
    """1. Una fila en «Registro Nimbus»."""
    sheets.append(sheets.tab(sh, "Registro Nimbus"), [[
        sheets.sheet_date(now), v.get("ChFlowTemp"), v.get("ChFlowSetpointTemp"),
        yn(v.get("IsHeatingPumpOn")), v.get("OutsideTemp"), v.get("DhwStorageTemperature"),
        yn(v.get("ZoneHeatRequest_1")), yn(v.get("ZoneHeatRequest_2")),
        v.get("ZoneMeasuredTemp_1"), v.get("ZoneMeasuredTemp_2"),
        v.get("ZoneDesiredTemp_1"), v.get("ZoneDesiredTemp_2"), plant_mode(v),
    ]])
    print("Registro: 1 fila añadida", flush=True)


def ajustes(ar, sh, now, v, force=False):
    """2. Foto en «Ajustes Nimbus» si los ajustes cambian o si no hay ninguna de hoy
    (con force=True, siempre: lo usa configurar.py para la foto de antes y después)."""
    settings = [v.get("DhwMode_txt", v.get("DhwMode")), v.get("DhwTimeProgComfortTemp"),
                v.get("DhwTimeProgEconomyTemp"), ar.comfort_slots("Dhw"),
                v.get("ZoneComfortTemp_1"), v.get("ZoneEconomyTemp_1"), ar.comfort_slots("ChZn1"),
                v.get("ZoneComfortTemp_2"), v.get("ZoneEconomyTemp_2"), ar.comfort_slots("ChZn2")]
    ws = sheets.tab(sh, "Ajustes Nimbus")
    rows = ws.get("A2:V", value_render_option="UNFORMATTED_VALUE",
                  date_time_render_option="SERIAL_NUMBER")
    quiet = yn(v.get("IsQuite"))
    mode = plant_mode(v)
    # Lo que cuenta como «ajustes»: columnas C–L, el modo silencioso (O), el modo
    # de la instalación (P) y la ida de calefacción con sus rangos (Q–V).
    # Exterior (B) y temperaturas de zona (M, N) se guardan pero no cuentan:
    # ya están en «Registro Nimbus» cada 10 min.
    flow = flow_columns(ar.flow_settings())
    current = settings + [quiet, mode] + flow
    last = [r for r in rows if r and isinstance(r[0], (int, float))]
    last = last[-1] if last else None
    if last:
        last = list(last) + [""] * (22 - len(last))  # Sheets corta las celdas vacías del final
        previous = last[2:12] + [last[14], last[15]] + last[16:22]
        last_day = sheets.from_serial(last[0]).date()
    else:
        previous, last_day = [], None
    changed = len(previous) != len(current) or not all(
        sheets.same(a, b) for a, b in zip(current, previous))
    if force or changed or last_day != now.date():
        sheets.append(ws, [[sheets.sheet_date(now), v.get("OutsideTemp"), *settings,
                            v.get("ZoneMeasuredTemp_1"), v.get("ZoneMeasuredTemp_2"),
                            quiet, mode, *flow]])
        print("Ajustes: nueva foto añadida", flush=True)
    else:
        print("Ajustes: sin cambios", flush=True)


def diario(ar, sh, now):
    """3. kWh diarios en «Nimbus» (solo días completos: hasta ayer)."""
    # Cerca de medianoche Ariston puede no haber pasado aún al día nuevo y los
    # valores quedarían asignados al día de al lado: esos minutos no se toca nada.
    minutes = now.hour * 60 + now.minute
    if minutes >= 23 * 60 + 50 or minutes < 20:
        print("Nimbus diario: cerca de medianoche, se deja para la próxima", flush=True)
        return
    ws = sheets.tab(sh, "Nimbus")
    # Con la pestaña vacía gspread devuelve [[]]: se cuentan solo filas con datos.
    existing = [r for r in ws.get("A2:D", value_render_option="UNFORMATTED_VALUE",
                                  date_time_render_option="SERIAL_NUMBER") if r]
    total = lambda ch, dhw: round((ch or 0) + (dhw or 0), 3)
    cell = lambda r, i: r[i] if len(r) > i else None
    by_date, updates = {}, []
    for i, r in enumerate(existing):
        if isinstance(r[0], (int, float)):
            by_date[sheets.from_serial(r[0]).date()] = (i + 2, r)
    from_api = {day: (ch, dhw) for day, ch, dhw in ar.daily_kwh() if day < now.date()}
    new_rows = []
    for day, (ch, dhw) in sorted(from_api.items()):
        if day not in by_date:
            new_rows.append([sheets.sheet_date(day), ch, dhw, total(ch, dhw)])
    for day, (row, r) in by_date.items():
        # Días que Ariston aún devuelve: se corrigen si cambian. Días más antiguos:
        # se deja lo que hay, pero el total (D) se recalcula si no cuadra.
        ch, dhw = from_api.get(day, (cell(r, 1), cell(r, 2)))
        if not (sheets.same(cell(r, 1), ch) and sheets.same(cell(r, 2), dhw)
                and sheets.same(cell(r, 3), total(ch, dhw))):
            updates.append({"range": f"B{row}:D{row}", "values": [[ch, dhw, total(ch, dhw)]]})
    if updates:
        ws.batch_update(updates, value_input_option="RAW")
    sheets.append(ws, new_rows)
    print(f"Nimbus diario: {len(new_rows)} días nuevos, {len(updates)} corregidos", flush=True)


def describe(e):
    """Mensaje de error sin datos privados."""
    if isinstance(e, RuntimeError):
        return str(e)  # mensajes propios, sin URLs
    if isinstance(e, requests.RequestException):
        return f"error de conexión con Ariston NET ({type(e).__name__})"
    return f"error inesperado ({type(e).__name__})"


def main():
    now = dt.datetime.now(TZ).replace(microsecond=0, tzinfo=None)
    try:
        ar = Ariston(os.environ["ARISTON_USER"], os.environ["ARISTON_PASSWORD"])
        sh = sheets.open_sheet()
        # Una sola lectura para el registro y los ajustes.
        v = ar.items(SAMPLE_ITEMS + SETTINGS_ITEMS, ZONE_SAMPLE_ITEMS + ZONE_SETTINGS_ITEMS)
    except Exception as e:
        print("Error al empezar:", describe(e), file=sys.stderr, flush=True)
        return 1
    failed = 0
    # Cada paso va por separado: si uno falla, los demás se hacen igual.
    for name, step in (("registro", lambda: registro(sh, now, v)),
                       ("ajustes", lambda: ajustes(ar, sh, now, v)),
                       ("consumo diario", lambda: diario(ar, sh, now))):
        try:
            step()
        except Exception as e:
            failed += 1
            print(f"Error en {name}:", describe(e), file=sys.stderr, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())