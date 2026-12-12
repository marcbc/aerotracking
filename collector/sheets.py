"""Escritura en la Google Sheet (cuenta de servicio de Google).

Variables de entorno:
  GOOGLE_SERVICE_ACCOUNT_JSON  contenido completo del JSON de la cuenta de servicio
  SHEET_ID                     id de la hoja (lo que va entre /d/ y /edit en la URL)
"""
import datetime as dt
import json
import os
import re

import gspread
from google.oauth2.service_account import Credentials

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
EPOCH = dt.datetime(1899, 12, 30)  # origen de los números de fecha de Sheets

# Pestañas: cabecera y formato de la columna A.
TABS = {
    "Lecturas": (
        ["Fecha y hora", "Lectura (kWh)", "Potencia (kW)", "Estado ICP"],
        "dd/mm/yyyy hh:mm:ss",
    ),
    "Registro Nimbus": (
        ["Fecha y hora", "Ida (°C)", "Consigna ida (°C)", "Bomba circulación",
         "Exterior (°C)", "Depósito ACS (°C)", "Día pide calor", "Noche pide calor",
         "Temp. día (°C)", "Temp. noche (°C)", "Consigna día (°C)", "Consigna noche (°C)",
         "Modo instalación"],
        "dd/mm/yyyy hh:mm",
    ),
    "Nimbus": (
        ["Fecha", "Calefacción (kWh)", "ACS (kWh)", "Total Nimbus (kWh)"],
        "dd/mm/yyyy",
    ),
    "Ajustes Nimbus": (
        ["Fecha y hora", "Exterior (°C)", "ACS modo", "ACS confort (°C)", "ACS reducida (°C)",
         "ACS franjas confort", "Día confort (°C)", "Día reducida (°C)", "Día franjas confort",
         "Noche confort (°C)", "Noche reducida (°C)", "Noche franjas confort",
         "Temp. zona día (°C)", "Temp. zona noche (°C)", "Modo silencioso",
         "Modo instalación", "Termorregulación automática", "Ida día (°C)",
         "Offset ida día", "Ida noche (°C)", "Offset ida noche", "Rangos ida y offset"],
        "dd/mm/yyyy hh:mm",
    ),
}


def mask(value):
    """En GitHub Actions, oculta el valor en el log (aparece como ***)."""
    if value and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{value}", flush=True)


def open_sheet():
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    return gspread.authorize(creds).open_by_key(os.environ["SHEET_ID"])


def tab(sh, name):
    """Devuelve la pestaña, creándola con cabecera y formato si no existe. Si existe
    pero le faltan columnas nuevas, las añade al final (con su cabecera)."""
    try:
        ws = sh.worksheet(name)
    except gspread.WorksheetNotFound:
        header, date_fmt = TABS[name]
        ws = sh.add_worksheet(title=name, rows=1000, cols=len(header))
        ws.update([header], "A1")
        ws.freeze(rows=1)
        ws.format("1:1", {"textFormat": {"bold": True}})
        ws.format("A2:A", {"numberFormat": {"type": "DATE_TIME", "pattern": date_fmt}})
        return ws
    add_missing_columns(ws, TABS[name][0])
    return ws


def add_missing_columns(ws, header):
    """Columnas nuevas siempre al final: las filas antiguas no se mueven y se quedan
    con la celda nueva vacía. La rejilla se amplía si hace falta (si no, Sheets
    rechaza escribir más allá de la última columna)."""
    if ws.col_count < len(header):
        ws.add_cols(len(header) - ws.col_count)
    current = ws.row_values(1)
    if len(current) < len(header):
        start = gspread.utils.rowcol_to_a1(1, len(current) + 1)
        ws.update([header[len(current):]], start)


def dates_in_column_a(ws):
    """Fechas de la columna A (sin cabecera) como datetime; las celdas vacías o
    de texto no convertible se ignoran."""
    values = ws.get("A2:A", value_render_option="UNFORMATTED_VALUE",
                    date_time_render_option="SERIAL_NUMBER")
    out = []
    for row in values:
        if row and isinstance(row[0], (int, float)):
            out.append(from_serial(row[0]))
    return out


def from_serial(serial):
    """Número de fecha de Sheets → datetime, redondeado al segundo (el número
    guardado tiene decimales que no dan el segundo exacto)."""
    return EPOCH + dt.timedelta(seconds=round(serial * 86400))


def same(a, b):
    """Compara dos valores de celda: 47, 47.0 y "47" cuentan como iguales;
    None y "" también."""
    def norm(x):
        if x is None or x == "":
            return ""
        try:
            return f"{float(x):g}"
        except (TypeError, ValueError):
            return str(x)
    return norm(a) == norm(b)


def sheet_date(d):
    """Texto que Sheets interpreta como fecha/hora en cualquier configuración regional."""
    if isinstance(d, dt.datetime):
        return d.strftime("%Y-%m-%d %H:%M:%S")
    return d.strftime("%Y-%m-%d")


def append(ws, rows):
    """Añade filas al final (USER_ENTERED: las fechas en texto se convierten) y da
    formato de fecha a la columna A de esas filas, para que no se vea el número."""
    if not rows:
        return
    res = ws.append_rows(rows, value_input_option="USER_ENTERED", table_range="A1")
    # updatedRange es p. ej. "'Registro Nimbus'!A5:L7"
    m = re.search(r"!A(\d+):[A-Z]+(\d+)$", res.get("updates", {}).get("updatedRange", ""))
    date_fmt = TABS.get(ws.title, (None, "dd/mm/yyyy hh:mm"))[1]
    if m:
        # Toda la columna hasta la última fila: así también se arreglan filas
        # antiguas que se quedaron sin formato.
        ws.format(f"A2:A{m.group(2)}",
                  {"numberFormat": {"type": "DATE_TIME", "pattern": date_fmt}})


def sort_by_date(ws, last_col):
    """Ordena las filas de datos por la columna A (fecha y hora)."""
    n = len(ws.col_values(1))
    if n > 2:
        ws.sort((1, "asc"), range=f"A2:{last_col}{n}")