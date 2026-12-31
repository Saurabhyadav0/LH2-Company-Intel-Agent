"""The Google Sheet: input list and output surface.

People fill Company and Website; the agent owns every other column. Typing "rerun" in Status
forces a fresh look. Rows are found by domain at write time, never by a remembered row number,
because someone may sort or insert rows while a run is in progress.
"""
import base64
import csv
import json
import time
from pathlib import Path
from urllib.parse import quote

from . import config, net

HEADERS = ["Company", "Website", "Status", "Fit", "Track", "Confidence", "Why", "Evidence",
           "Follow-up question", "Last checked (UTC)"]


class GoogleSheet:
    def __init__(self):
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.service_account import Credentials

        raw = config.GOOGLE_SERVICE_ACCOUNT_JSON.strip()
        info = json.loads(raw if raw.startswith("{") else base64.b64decode(raw))
        creds = Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.http = AuthorizedSession(creds)
        self.base = f"https://sheets.googleapis.com/v4/spreadsheets/{config.SHEET_ID}"

    def _call(self, method: str, path: str, **kw) -> dict:
        for attempt in range(4):
            r = self.http.request(method, self.base + path, timeout=30, **kw)
            if r.status_code not in (429, 500, 502, 503) or attempt == 3:
                break
            time.sleep(2 ** attempt * 2)
        if not r.ok:
            raise RuntimeError(f"Sheets API {r.status_code}: {r.text[:200]}")
        return r.json()

    def grid(self) -> list[list[str]]:
        tab = quote(f"'{config.SHEET_TAB}'")
        return self._call("GET", f"/values/{tab}").get("values", [])

    def write(self, cells: list[tuple[int, int, str]]) -> None:
        # RAW: text from the web or the LLM is stored as text and never evaluated as a formula.
        data = [{"range": f"'{config.SHEET_TAB}'!{column(c)}{r + 1}", "values": [[v]]}
                for r, c, v in cells]
        self._call("POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": data})


class CsvSheet:
    """Local stand-in with the same two methods, so the pipeline runs without Google."""

    def __init__(self, path: str):
        self.path = Path(path)

    def grid(self) -> list[list[str]]:
        with self.path.open(newline="") as f:
            return list(csv.reader(f))

    def write(self, cells: list[tuple[int, int, str]]) -> None:
        grid = self.grid()
        for r, c, v in cells:
            while len(grid) <= r:
                grid.append([])
            grid[r] += [""] * (c + 1 - len(grid[r]))
            grid[r][c] = str(v)
        with self.path.open("w", newline="") as f:
            csv.writer(f).writerows(grid)


def column(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def open_sheet():
    if config.SHEET_CSV:
        return CsvSheet(config.SHEET_CSV)
    if config.SHEET_ID and config.GOOGLE_SERVICE_ACCOUNT_JSON:
        return GoogleSheet()
    raise RuntimeError("No sheet configured: set SHEET_ID and GOOGLE_SERVICE_ACCOUNT_JSON")


def ensure_headers(sheet) -> None:
    grid = sheet.grid()
    have = [h.strip() for h in grid[0]] if grid else []
    missing = [h for h in HEADERS if h not in have]
    if missing:
        sheet.write([(0, len(have) + i, h) for i, h in enumerate(missing)])


def read_rows(sheet) -> list[dict]:
    """Rows that name a company, as {row, name, website, key, status}."""
    grid = sheet.grid()
    if not grid:
        return []
    index = {h.strip(): i for i, h in enumerate(grid[0])}

    def cell(line, header):
        i = index.get(header)
        return line[i].strip() if i is not None and i < len(line) else ""

    out = []
    for n, line in enumerate(grid[1:], start=1):
        name, website = cell(line, "Company"), cell(line, "Website")
        if name or website:
            key = net.host_of(website)
            out.append(dict(row=n, name=name or key, website=website, key=key,
                            status=cell(line, "Status")))
    return out


def write_fields(sheet, match, fields: dict[str, str]) -> int:
    """Write {header: value} into every row for which match(row) is true."""
    grid = sheet.grid()
    index = {h.strip(): i for i, h in enumerate(grid[0])} if grid else {}
    targets = [r["row"] for r in read_rows(sheet) if match(r)]
    cells = [(row, index[h], v) for row in targets for h, v in fields.items() if h in index]
    if cells:
        sheet.write(cells)
    return len(targets)
