"""Constantes y selectores CSS para el scraper RUES."""

RUES_ORIGIN = "https://www.rues.org.co"

CARD_RESULT_SELECTOR = "div.card-result"

CARD_TITLE_SELECTOR = "p.font-rues--large.filtro__titulo"

VER_INFO_SELECTOR = 'a.text-end.pe-2:has-text("Ver información")'

NO_RESULTS_SELECTOR = "div.alert.alert-info"

DETAIL_TABS = {
	"informacion_general": "Información general",
	"actividad_economica": "Actividad económica",
	"representante_legal": "Representante legal",
	"propietario_establecimiento": "Propietario / Establecimiento",
}
