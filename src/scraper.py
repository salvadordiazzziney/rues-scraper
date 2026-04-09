"""Orquestación de navegación y scraping de RUES."""
from __future__ import annotations

import random
import time
from typing import Any, Callable

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from .config import CARD_RESULT_SELECTOR, CARD_TITLE_SELECTOR, NO_RESULTS_SELECTOR, RUES_ORIGIN, VER_INFO_SELECTOR
from .extractors import extract_detail

_BACKOFF_BASE_S = 30.0
_BACKOFF_MAX_S = 60.0
_BACKOFF_MAX_RETRIES = 3


def _backoff_wait(attempt: int, base: float = _BACKOFF_BASE_S, cap: float = _BACKOFF_MAX_S) -> float:
    return min(cap, base * (2 ** attempt)) + random.uniform(5, 15)


def _page_debug_snippet(page) -> str:
    """Retorna un resumen corto del estado de la página para debug."""
    try:
        url = page.url
        title = page.title()
        body = page.locator("body").inner_text()[:200] if page.locator("body").count() else "(sin body)"
        return f"url={url} | title={title!r} | body={body!r}"
    except Exception as e:
        return f"(error leyendo página: {e!r})"


def _is_rate_limited(page) -> bool:
    """Retorna True si la página actual muestra HTTP 429 (cualquier variante)."""
    try:
        content = page.content().lower()
        return (
            "http error 429" in content
            or "429 too many requests" in content
            or "too many requests" in content
            or "this page isn&#39;t working" in content
            or "this page isn't working" in content
        )
    except Exception:
        return False


def _goto_with_backoff(
    page,
    url: str,
    max_retries: int = _BACKOFF_MAX_RETRIES,
    base_wait_s: float = _BACKOFF_BASE_S,
) -> bool:
    """Navega a *url* con reintento exponencial en caso de HTTP 429.

    Retorna True si la navegación fue exitosa, False si agotó los reintentos.
    Puede lanzar PlaywrightError en errores distintos a 429.
    """
    for attempt in range(max_retries + 1):
        print(f"[DEBUG] goto intento {attempt + 1}/{max_retries + 1}: {url}", flush=True)
        try:
            response = page.goto(url, wait_until="domcontentloaded")
        except PlaywrightError as exc:
            # ERR_HTTP_RESPONSE_CODE_FAILURE = server returned 4xx/5xx (typically 429)
            is_http_error = "ERR_HTTP_RESPONSE_CODE_FAILURE" in str(exc)
            if attempt == max_retries or not is_http_error:
                raise
            wait_s = _backoff_wait(attempt)
            print(f"[429] Servidor rechazó la conexión (intento {attempt + 1}/{max_retries}). Esperando {wait_s:.0f}s...", flush=True)
            time.sleep(wait_s)
            continue
        status = response.status if response is not None else 0
        if status != 429 and not _is_rate_limited(page):
            return True
        if attempt == max_retries:
            return False
        wait_s = _backoff_wait(attempt)
        print(f"[429] Rate limited. Esperando {wait_s:.0f}s antes de reintentar ({attempt + 1}/{max_retries})...", flush=True)
        time.sleep(wait_s)
    return False


def _reload_with_backoff(
    page,
    max_retries: int = _BACKOFF_MAX_RETRIES,
    base_wait_s: float = _BACKOFF_BASE_S,
) -> bool:
    """Recarga la página actual con backoff exponencial hasta que deje de ser 429.

    Retorna True si la página ya no es 429 tras algún intento.
    """
    for attempt in range(max_retries + 1):
        if not _is_rate_limited(page):
            return True
        if attempt == max_retries:
            return False
        wait_s = _backoff_wait(attempt)
        print(f"[429] Rate limited (detalle). Esperando {wait_s:.0f}s antes de recargar ({attempt + 1}/{max_retries})...", flush=True)
        time.sleep(wait_s)
        try:
            page.reload(wait_until="domcontentloaded")
        except PlaywrightError:
            return False
    return False


# Índice (0-based) del li de paginación que corresponde a «siguiente página».
# El primero (0) es «anterior», el segundo (1) es «siguiente».
_NEXT_PAGE_LI_IDX = 1


def _has_next_page(page) -> bool:
    """Retorna True si el botón de siguiente página está activo (sin clase 'disabled')."""
    items = page.locator("li.page-item.px-2")
    if items.count() <= _NEXT_PAGE_LI_IDX:
        return False
    cls = items.nth(_NEXT_PAGE_LI_IDX).get_attribute("class") or ""
    return "disabled" not in cls


def _advance_to_page(page, target_page: int) -> bool:
    """Desde la página 1 de resultados, avanza haciendo clic en «siguiente» hasta target_page.

    Asume que la página ya está en la página 1. Retorna False si falla la navegación.
    """
    for _ in range(target_page - 1):
        try:
            page.locator("li.page-item.px-2").nth(_NEXT_PAGE_LI_IDX).locator(
                "a.page-link.paginacion__item"
            ).click()
            page.locator(CARD_RESULT_SELECTOR).first.wait_for(state="visible", timeout=15_000)
        except PlaywrightTimeoutError:
            return False
    return True


def _extract_all_results(
    page,
    nid: str,
    source: str,
    base: dict[str, Any],
    reapply_fn: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """Itera todas las páginas de resultados extrayendo cada detalle.

    Después de cada go_back(), llama a reapply_fn() (si se proporciona) para
    restaurar filtros y luego avanza hasta la página correcta.
    """
    all_results: list[dict[str, Any]] = []
    current_page_num = 1

    while True:
        count = page.locator(CARD_RESULT_SELECTOR).count()

        for i in range(count):
            card = page.locator(CARD_RESULT_SELECTOR).nth(i)
            title_el = card.locator(CARD_TITLE_SELECTOR).first
            company_name = title_el.inner_text().strip() if title_el.count() else ""

            link = page.locator(VER_INFO_SELECTOR).nth(i)
            try:
                link.wait_for(state="visible", timeout=5_000)
            except PlaywrightTimeoutError:
                all_results.append({"nid": nid, "source": source, **base, "company_name": company_name, "error": f"ver_info_{i}_no_visible"})
                continue

            link.click()
            print(f"[DEBUG] NID={nid} resultado {i + 1}/{count} pág={current_page_num}: navegando al detalle...", flush=True)

            try:
                page.wait_for_url("**/detalle**", timeout=15_000)
            except PlaywrightTimeoutError:
                # La navegación no llegó a /detalle: puede ser 429 en otra URL
                rate_limited = _is_rate_limited(page)
                if rate_limited:
                    wait_s = _BACKOFF_BASE_S + random.uniform(5, 15)
                    print(f"[429] Rate limited en detalle (URL inesperada). Esperando {wait_s:.0f}s...", flush=True)
                    time.sleep(wait_s)
                error_tag = f"detalle_{i}_rate_limited_429" if rate_limited else f"detalle_{i}_no_cargo"
                all_results.append({"nid": nid, "source": source, **base, "company_name": company_name, "error": error_tag})
                # Intentar recuperar el estado
                page.go_back()
                if reapply_fn and not reapply_fn():
                    return all_results
                if not _advance_to_page(page, current_page_num):
                    return all_results
                continue

            try:
                page.wait_for_load_state("networkidle", timeout=10_000)
            except PlaywrightTimeoutError:
                pass

            # 429 check: el servidor puede devolver 429 al navegar al detalle
            if _is_rate_limited(page):
                if not _reload_with_backoff(page):
                    all_results.append({"nid": nid, "source": source, **base, "company_name": company_name, "error": f"detalle_{i}_rate_limited_429"})
                    page.go_back()
                    if reapply_fn and not reapply_fn():
                        return all_results
                    if not _advance_to_page(page, current_page_num):
                        return all_results
                    continue

            # Wait for detail content to load — retry with reload if needed
            detail_loaded = False
            for detail_attempt in range(3):
                try:
                    page.locator(".registroapi").first.wait_for(state="visible", timeout=15_000)
                    detail_loaded = True
                    break
                except PlaywrightTimeoutError:
                    if detail_attempt < 2:
                        wait_s = 10 + random.uniform(3, 8)
                        print(f"[DEBUG] NID={nid} detalle {i}: .registroapi no visible (intento {detail_attempt + 1}/3). Recargando tras {wait_s:.0f}s...", flush=True)
                        time.sleep(wait_s)
                        try:
                            page.reload(wait_until="domcontentloaded")
                            try:
                                page.wait_for_load_state("networkidle", timeout=15_000)
                            except PlaywrightTimeoutError:
                                pass
                        except PlaywrightError:
                            break

            if not detail_loaded:
                print(f"[DEBUG] NID={nid} detalle {i}: contenido no cargó tras 3 intentos", flush=True)
                all_results.append({"nid": nid, "source": source, **base, "company_name": company_name, "detail_url": page.url, "error": f"detalle_{i}_contenido_vacio"})
                page.go_back()
                if reapply_fn:
                    if not reapply_fn():
                        return all_results
                else:
                    try:
                        page.locator(CARD_RESULT_SELECTOR).first.wait_for(state="visible", timeout=15_000)
                    except PlaywrightTimeoutError:
                        return all_results
                if not _advance_to_page(page, current_page_num):
                    return all_results
                continue

            sections = extract_detail(page)

            # Detect silent failures: if all sections empty, treat as error
            all_empty = (
                not sections.get("informacion_general")
                and not sections.get("actividad_economica")
                and not sections.get("representante_legal")
            )
            if all_empty:
                print(f"[DEBUG] NID={nid} detalle {i}: secciones vacías pese a .registroapi visible", flush=True)
                all_results.append({"nid": nid, "source": source, **base, "company_name": company_name, "detail_url": page.url, "error": f"detalle_{i}_contenido_vacio"})
            else:
                all_results.append({"nid": nid, "source": source, **base, "company_name": company_name, "detail_url": page.url, "sections": sections})

            # Volver a los resultados y restaurar el estado de paginación
            page.go_back()
            if reapply_fn:
                if not reapply_fn():
                    return all_results
            else:
                try:
                    page.locator(CARD_RESULT_SELECTOR).first.wait_for(state="visible", timeout=15_000)
                except PlaywrightTimeoutError:
                    return all_results

            if not _advance_to_page(page, current_page_num):
                return all_results

        if not _has_next_page(page):
            break

        try:
            page.locator("li.page-item.px-2").nth(_NEXT_PAGE_LI_IDX).locator(
                "a.page-link.paginacion__item"
            ).click()
            page.locator(CARD_RESULT_SELECTOR).first.wait_for(state="visible", timeout=15_000)
        except PlaywrightTimeoutError:
            break

        current_page_num += 1

    return all_results


def scrape_nid(context, nid: str, timeout_ms: int = 60_000) -> list[dict[str, Any]]:
    page = context.new_page()
    page.set_default_timeout(timeout_ms)

    search_url = f"{RUES_ORIGIN}/buscar/RM/{nid}"
    try:
        ok = _goto_with_backoff(page, search_url)
    except PlaywrightError as exc:
        page.close()
        return [{"nid": nid, "source": "normal", "error": "goto_error", "exception": repr(exc), "search_url": search_url}]
    if not ok:
        page.close()
        return [{"nid": nid, "source": "normal", "error": "rate_limited_429", "search_url": search_url}]

    # Wait for AJAX search to complete — a single long wait is better than
    # repeated goto reloads, which cancel the in-flight request and worsen throttling.
    _AJAX_WAIT_MS = 60_000  # single wait per navigation attempt

    def _wait_for_search_result() -> bool:
        """Waits up to _AJAX_WAIT_MS for cards or no-results to appear.
        Returns True if cards were found (loaded=True case)."""
        print(f"[DEBUG] NID={nid}: {_page_debug_snippet(page)}", flush=True)
        if _is_rate_limited(page):
            print(f"[DEBUG] NID={nid}: rate limited detectado en contenido", flush=True)
            return False
        try:
            page.wait_for_function(
                """() => {
                    return document.querySelectorAll('div.card-result').length > 0 ||
                           document.querySelectorAll('div.alert.alert-info').length > 0;
                }""",
                timeout=_AJAX_WAIT_MS,
            )
        except (PlaywrightTimeoutError, PlaywrightError):
            pass
        if _is_rate_limited(page):
            print(f"[DEBUG] NID={nid}: rate limited tras espera AJAX", flush=True)
            return False
        if page.locator(CARD_RESULT_SELECTOR).count() > 0:
            print(f"[DEBUG] NID={nid}: cards encontrados", flush=True)
            return True
        no_results_el = page.locator(NO_RESULTS_SELECTOR)
        if no_results_el.count() > 0:
            alert_text = (no_results_el.first.inner_text() or "").strip().lower()
            if "no se encontraron resultados" in alert_text:
                print(f"[DEBUG] NID={nid}: no se encontraron resultados (antes de filtro cancelada)", flush=True)
                return False  # not loaded, but not an error — try cancelled filter
        return False

    loaded = False
    try:
        loaded = _wait_for_search_result()
        if not loaded and not _is_rate_limited(page):
            # One goto retry in case the initial navigation was flaky
            wait_s = _backoff_wait(0)
            print(f"[RETRY] NID={nid}: nada cargó. Esperando {wait_s:.0f}s antes de recargar...", flush=True)
            time.sleep(wait_s)
            try:
                page.goto(search_url, wait_until="domcontentloaded")
            except PlaywrightError as exc:
                page.close()
                return [{"nid": nid, "source": "normal", "error": "goto_error", "exception": repr(exc), "search_url": search_url}]
            loaded = _wait_for_search_result()
    except Exception as loop_exc:
        print(f"[DEBUG] NID={nid}: excepción inesperada en espera AJAX: {loop_exc!r}", flush=True)
        loaded = False

    # If no cards yet, try including cancelled results via filter
    if not loaded:
        try:
            chk = page.locator("#chk_cancelada")
            if chk.count() > 0 and chk.is_visible() and not chk.is_checked():
                chk.click()
                page.locator("button.btn.btn-sm.btn-outline-primary.pt-2.w-100", has_text="Filtrar").click()
                try:
                    page.wait_for_load_state("networkidle", timeout=10_000)
                except PlaywrightTimeoutError:
                    pass
                try:
                    page.locator(CARD_RESULT_SELECTOR).first.wait_for(state="visible", timeout=10_000)
                    loaded = True
                    print(f"[DEBUG] NID={nid}: resultados encontrados tras filtro cancelada", flush=True)
                except PlaywrightTimeoutError:
                    pass
        except Exception:
            pass

    if not loaded:
        # Check for genuine no results (after cancelled filter attempt)
        no_results_el = page.locator(NO_RESULTS_SELECTOR)
        if no_results_el.count() > 0:
            alert_text = (no_results_el.first.inner_text() or "").strip().lower()
            if "no se encontraron resultados" in alert_text:
                print(f"[DEBUG] NID={nid}: sin resultados (incluyendo canceladas)", flush=True)
                page.close()
                return [{"nid": nid, "source": "normal", "status": "no_results", "search_url": search_url}]
        error_type = "rate_limited_429" if _is_rate_limited(page) else "card_result_no_aparecio"
        print(f"[DEBUG] NID={nid}: error tras intentos: {error_type}", flush=True)
        page.close()
        return [{"nid": nid, "source": "normal", "error": error_type, "search_url": search_url}]

    def _apply_filter() -> bool:
        """Asegura que #chk_cancelada esté marcado para incluir resultados cancelados.

        Se llama tanto en el setup inicial como tras go_back()."""
        try:
            try:
                page.wait_for_load_state("networkidle", timeout=10_000)
            except PlaywrightTimeoutError:
                pass
            chk = page.locator("#chk_cancelada")
            if chk.count() > 0 and chk.is_visible() and not chk.is_checked():
                chk.click()
                page.locator("button.btn.btn-sm.btn-outline-primary.pt-2.w-100", has_text="Filtrar").click()
                try:
                    page.wait_for_load_state("networkidle", timeout=10_000)
                except PlaywrightTimeoutError:
                    pass
            page.locator(CARD_RESULT_SELECTOR).first.wait_for(state="visible", timeout=15_000)
            return True
        except PlaywrightTimeoutError:
            return False

    if not _apply_filter():
        print(f"[DEBUG] NID={nid}: filtro_no_cargo — {_page_debug_snippet(page)}", flush=True)
        page.close()
        return [{"nid": nid, "source": "normal", "error": "filtro_no_cargo", "search_url": search_url}]

    results = _extract_all_results(page, nid, "normal", {"search_url": search_url}, reapply_fn=_apply_filter)
    page.close()
    return results


def scrape_nid_advanced(context, nid: str, timeout_ms: int = 60_000) -> list[dict[str, Any]]:
    """Búsqueda avanzada: /busqueda-avanzada → escribir NIT → buscar → ver info → detalle."""
    page = context.new_page()
    page.set_default_timeout(timeout_ms)

    page.goto(f"{RUES_ORIGIN}/busqueda-avanzada", wait_until="domcontentloaded")

    try:
        nit_input = page.locator("#id-Nit")
        nit_input.wait_for(state="visible", timeout=10_000)
        nit_input.fill(nid)
        page.locator('button.btn.btn-primary.btn-lg.btn-block.btn-busqueda[type="submit"]').click()
    except PlaywrightTimeoutError:
        page.close()
        return [{"nid": nid, "source": "avanzada", "error": "form_no_cargo"}]

    try:
        page.locator(CARD_RESULT_SELECTOR).first.wait_for(state="visible", timeout=15_000)
    except PlaywrightTimeoutError:
        page.close()
        return [{"nid": nid, "source": "avanzada", "error": "card_result_no_aparecio"}]

    results = _extract_all_results(page, nid, "avanzada", {})
    page.close()
    return results
