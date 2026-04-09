"""CLI y punto de entrada del scraper RUES."""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright
import openpyxl
from .scraper import scrape_nid, scrape_nid_advanced


# ---------------------------------------------------------------------------
# I/O
# ---------------------------------------------------------------------------

def read_nids(path: Path) -> list[str]:
	"""Lee NIDs de la primera columna de un Excel (fila 1 = encabezado)."""
	
	wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
	ws = wb.active
	nids: list[str] = []
	for row in ws.iter_rows(min_row=2, max_col=1, values_only=True): # type: ignore
		val = row[0]
		if val is not None:
			nids.append(str(val).strip())
	wb.close()
	return nids


def append_jsonl(f, rows: list[dict[str, Any]]) -> None:
	"""Escribe filas en un archivo JSONL ya abierto y hace flush inmediato."""
	for row in rows:
		f.write(json.dumps(row, ensure_ascii=False) + "\n")
	f.flush()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
	p = argparse.ArgumentParser(
		prog="rues-scraper",
		description="Scraper RUES: busca por NID, abre el detalle y extrae las 4 pestañas.",
	)
	p.add_argument("--input", default=None,
		help="Archivo Excel con NIDs en la primera columna. Default: Nit_test.xlsx")
	p.add_argument("--output", default="out/rues.jsonl",
		help="Archivo JSONL de salida. Default: out/rues.jsonl")
	p.add_argument("--headed", action="store_true",
		help="Abrir navegador visible (no headless).")
	p.add_argument("--slowmo", type=int, default=0,
		help="SlowMo en ms para depuración.")
	p.add_argument("--timeout-ms", type=int, default=60_000,
		help="Timeout por operación Playwright en ms.")
	p.add_argument("--sleep-ms", type=int, default=3000,
		help="Pausa entre NIDs en ms. Default: 3000")
	p.add_argument("--nid-retries", type=int, default=2,
		help="Reintentos por NID si falla (con backoff). Default: 2")
	return p


def main(argv: list[str] | None = None) -> int:
	args = build_arg_parser().parse_args(argv)

	input_path = Path(args.input) if args.input else Path("Nit_test.xlsx")
	if not input_path.exists():
		print(f"Archivo de entrada no encontrado: {input_path}", file=sys.stderr)
		return 2

	nids = read_nids(input_path)
	if not nids:
		print(f"No hay NIDs en: {input_path}", file=sys.stderr)
		return 2

	output_path = Path(args.output)
	output_path.parent.mkdir(parents=True, exist_ok=True)
	total_written = 0

	with output_path.open("w", encoding="utf-8") as out_f, sync_playwright() as pw:
		browser = pw.chromium.launch(
			headless=not args.headed,
			slow_mo=args.slowmo,
			channel="msedge",
		)
		context = browser.new_context(
			locale="es-CO",
			user_agent=(
				"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
				"(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
			),
		)

		for idx, nid in enumerate(nids, start=1):
			# Búsqueda normal con reintentos a nivel de NID
			nid_results = None
			for nid_attempt in range(args.nid_retries + 1):
				try:
					nid_results = scrape_nid(context, nid, timeout_ms=args.timeout_ms)
					errors = [r for r in nid_results if "error" in r]

					# Si no hay errores o es "no_results", aceptar el resultado
					if not errors:
						break

					# Si hay errores y quedan reintentos, esperar y reintentar
					if nid_attempt < args.nid_retries:
						error_types = set(r.get("error", "?") for r in errors)
						wait_s = 30 * (2 ** nid_attempt) + random.uniform(5, 15)
						print(f"[NID-RETRY] {nid}: errores={error_types}. Esperando {wait_s:.0f}s (intento {nid_attempt + 1}/{args.nid_retries})...", flush=True)
						time.sleep(wait_s)
						continue
					break

				except Exception as ex:
					nid_results = [{"nid": nid, "source": "normal", "error": "exception", "exception": repr(ex)}]
					if nid_attempt < args.nid_retries:
						wait_s = 30 * (2 ** nid_attempt) + random.uniform(5, 15)
						print(f"[NID-RETRY] {nid}: EXCEPTION {ex!r}. Esperando {wait_s:.0f}s (intento {nid_attempt + 1}/{args.nid_retries})...", flush=True)
						time.sleep(wait_s)
						continue
					print(f"[{idx}/{len(nids)}] {nid} (normal): EXCEPTION {ex!r}", file=sys.stderr)
					break

			append_jsonl(out_f, nid_results)
			total_written += len(nid_results)
			errors = [r for r in nid_results if "error" in r]
			no_results = all(r.get("status") == "no_results" for r in nid_results)
			if no_results:
				status = "SIN RESULTADOS"
			elif not errors:
				status = f"OK ({len(nid_results)} registros)"
			else:
				error_types = ", ".join(set(r.get("error", "?") for r in errors))
				status = f"{len(errors)} errores / {len(nid_results)} registros [{error_types}]"
			print(f"[{idx}/{len(nids)}] {nid} (normal): {status}")

			if args.sleep_ms:
				time.sleep(args.sleep_ms / 1000)
				'''
			# Búsqueda avanzada
			try:
				nid_results = scrape_nid_advanced(context, nid, timeout_ms=args.timeout_ms)
				results.extend(nid_results)
				errors = [r for r in nid_results if "error" in r]
				status = f"OK ({len(nid_results)} registros)" if not errors else f"{len(errors)} errores / {len(nid_results)} registros"
				print(f"[{idx}/{len(nids)}] {nid} (avanzada): {status}")
			except Exception as ex:
				results.append({"nid": nid, "source": "avanzada", "error": "exception", "exception": repr(ex)})
				print(f"[{idx}/{len(nids)}] {nid} (avanzada): EXCEPTION {ex!r}", file=sys.stderr)

			if args.sleep_ms:
				time.sleep(args.sleep_ms / 1000)
            '''
		context.close()
		browser.close()

	print(f"Listo: {total_written} resultados -> {args.output}")
	return 0

