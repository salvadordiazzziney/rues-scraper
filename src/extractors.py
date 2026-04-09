"""Funciones de extracción de datos del DOM de RUES."""
from __future__ import annotations

import re
from typing import Any

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from .config import DETAIL_TABS


def _norm_key(label: str) -> str:
	"""Normaliza un label en español a clave de diccionario limpia."""
	key = label.strip().lower()
	key = re.sub(r"\s+", " ", key)
	for orig, repl in [("á","a"),("é","e"),("í","i"),("ó","o"),("ú","u"),("ñ","n")]:
		key = key.replace(orig, repl)
	key = re.sub(r"[^a-z0-9 ]+", "", key)
	return key.strip().replace(" ", "_")


def _click_tab(page, tab_label: str) -> bool:
	"""Hace click en una pestaña (.nav-item) por su texto. Retorna True si la encontró."""
	tab = page.locator(".nav-item").filter(has_text=tab_label).first
	try:
		if tab.count() and tab.is_visible():
			tab.click()
			try:
				page.wait_for_load_state("networkidle", timeout=8_000)
			except Exception:
				pass
			# Wait for tab content to actually render
			try:
				page.locator(".registroapi:visible, div.legal, div.accordion-item").first.wait_for(state="visible", timeout=8_000)
			except Exception:
				page.wait_for_timeout(1_500)
			return True
	except Exception:
		pass
	return False


def extract_registroapi(page) -> dict[str, str]:
	"""Extrae pares etiqueta/valor de los bloques .registroapi visibles.

	Cada bloque tiene:
	  - .registroapi__etiqueta  → nombre del campo
	  - .registroapi__valor     → valor del campo
	"""
	items = page.locator(".registroapi:visible")
	count = items.count()
	if count == 0:
		return {}

	data: dict[str, str] = {}
	for i in range(count):
		item = items.nth(i)
		try:
			label_el = item.locator(".registroapi__etiqueta").first
			value_el = item.locator(".registroapi__valor").first
			label = label_el.inner_text().strip() if label_el.count() else ""
			value = value_el.inner_text().strip() if value_el.count() else ""
		except Exception:
			continue
		if not label or not value:
			continue
		key = _norm_key(label)
		if key in data and data[key] != value:
			n = 2
			while f"{key}_{n}" in data:
				n += 1
			data[f"{key}_{n}"] = value
		else:
			data[key] = value
	return data


def extract_representante_legal(page) -> list[str]:
	"""Extrae la info de representante legal del div.legal.

	El contenido viene como texto separado por <br>.
	Retorna una lista de líneas no vacías.
	"""
	legal_div = page.locator("div.legal")

	try:
		page.wait_for_function(
			"""() => {
				const el = document.querySelector('div.legal');
				return el && el.innerText.trim().length > 0;
			}""",
			timeout=10_000,
		)
	except PlaywrightTimeoutError:
		return []
	html = legal_div.first.inner_html()

	lines = re.split(r"<br\s*/?>", html)
	lines = [re.sub(r"<[^>]+>", "", ln).strip() for ln in lines]
	lines = [ln.replace("&nbsp;", " ") for ln in lines]

	return [ln for ln in lines if ln]


def _propietarios_has_next_page(page) -> bool:
	"""Retorna True si el botón «siguiente» de la paginación de propietarios está activo."""
	items = page.locator("li.page-item.px-2")
	# El primer li es «anterior», el segundo es «siguiente».
	if items.count() < 2:
		return False
	cls = items.nth(1).get_attribute("class") or ""
	return "disabled" not in cls


def _extract_propietarios_page(page) -> list[dict[str, Any]]:
	"""Extrae los accordion-items de propietarios de la página actualmente visible."""
	items = page.locator("div.accordion-item")
	count = items.count()
	propietarios: list[dict[str, Any]] = []
	for i in range(count):
		item = items.nth(i)
		header = item.locator("h2.accordion-header").first
		nombre = header.inner_text().strip() if header.count() else ""
		try:
			header.click()
			page.wait_for_timeout(400)
		except Exception:
			pass

		reg_items = item.locator(".registroapi")
		data: dict[str, str] = {}
		for j in range(reg_items.count()):
			reg = reg_items.nth(j)
			try:
				label = reg.locator(".registroapi__etiqueta").first.inner_text().strip()
				value = reg.locator(".registroapi__valor").first.inner_text().strip()
			except Exception:
				continue
			if label and value:
				data[_norm_key(label)] = value

		propietarios.append({"nombre": nombre, **data})
	return propietarios


def extract_propietarios(page) -> list[dict[str, Any]]:
	"""Extrae todos los propietarios/establecimientos del accordion, con paginación.

	Cada accordion-item tiene:
	  - h2.accordion-header → nombre del propietario
	  - registroapi bloques → etiqueta/valor (igual que info general)
	Retorna una lista de dicts, uno por propietario.
	"""
	try:
		page.wait_for_function(
			"""() => {
				const items = document.querySelectorAll('div.accordion-item');
				return items.length > 0;
			}""",
			timeout=10_000,
		)
	except PlaywrightTimeoutError:
		return []

	if page.locator("div.accordion-item").count() == 0:
		return []

	propietarios: list[dict[str, Any]] = []

	while True:
		propietarios.extend(_extract_propietarios_page(page))

		if not _propietarios_has_next_page(page):
			break

		try:
			page.locator("li.page-item.px-2").nth(1).locator(
				"a.page-link.paginacion__item"
			).click()
			page.wait_for_function(
				"""() => {
					const items = document.querySelectorAll('div.accordion-item');
					return items.length > 0;
				}""",
				timeout=10_000,
			)
		except Exception:
			break

	return propietarios


def extract_detail(page) -> dict[str, Any]:
	"""Extrae las 4 pestañas de la página /detalle ya cargada."""
	sections: dict[str, Any] = {}
	_click_tab(page, DETAIL_TABS["informacion_general"])
	sections["informacion_general"] = extract_registroapi(page)

	_click_tab(page, DETAIL_TABS["actividad_economica"])
	sections["actividad_economica"] = extract_registroapi(page)

	_click_tab(page, DETAIL_TABS["representante_legal"])
	sections["representante_legal"] = extract_representante_legal(page)

	_click_tab(page, DETAIL_TABS["propietario_establecimiento"])
	sections["propietario_establecimiento"] = extract_propietarios(page)

	return sections
