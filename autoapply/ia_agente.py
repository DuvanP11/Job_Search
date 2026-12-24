#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""La IA (Claude u otro proveedor) decide QUÉ buscar y QUÉ tan afín es cada vacante.

Dos funciones, ambas opcionales y activables desde Preferencias:

* `sugerir_cargos`: a partir de tu experiencia y estudios propone los cargos a
  buscar en los portales (se suman a los que escribiste a mano).
* `evaluar_oferta_ia`: lee la vacante completa contra tu perfil y da una
  afinidad 0-100 con fortalezas y brechas.

Lo que NO cambia: los requisitos excluyentes y los filtros siguen siendo
determinísticos (matching.py). La IA solo mueve el puntaje de ofertas que ya
pasaron los filtros; nunca convierte en "apta" una oferta descartada. Si la IA
falla, se sigue igual que sin IA.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from .ai import AIError

logger = logging.getLogger(__name__)

MAX_CARGOS_IA = 6
MAX_EVALUACIONES_POR_BUSQUEDA = 25
PESO_IA = 0.5          # puntaje final = (1 - PESO_IA) * reglas + PESO_IA * IA
RECOMENDACIONES = ('postular', 'revisar', 'descartar')

_SISTEMA_BUSQUEDA = (
    'Eres un reclutador experto en el mercado laboral de Colombia y Latinoamérica. '
    'A partir de la experiencia y los estudios REALES de un candidato propones los títulos de cargo '
    'con los que debe buscar empleo en portales como Computrabajo o ElEmpleo. '
    'Propones cargos a los que el candidato puede aplicar con lo que ya tiene, sin exagerar su nivel.'
)

_SISTEMA_EVALUACION = (
    'Eres un reclutador riguroso. Comparas una vacante con el perfil REAL de un candidato y estimas su afinidad. '
    'No supones experiencia, estudios ni habilidades que el perfil no menciona. '
    'Tu evaluación ayuda al candidato a decidir a qué vacantes postularse.'
)


# ----------------------------------------------------------------- utilidades

def _texto(v: Any) -> str:
    if isinstance(v, dict):
        return str(v.get('nombre') or v.get('titulo') or v.get('idioma') or '')
    return str(v or '')


def resumen_candidato(c: Dict[str, Any], limite: int = 6000) -> str:
    """Perfil en texto plano para el prompt. Solo datos que el usuario ya tiene en su perfil."""
    partes = []
    if c.get('titular'):
        partes.append(f"Titular: {c['titular']}")
    if c.get('resumen'):
        partes.append(f"Resumen: {c['resumen']}")
    if c.get('anios_experiencia'):
        partes.append(f"Años de experiencia: {c['anios_experiencia']}")
    if c.get('ciudad'):
        partes.append(f"Ciudad: {c['ciudad']}")
    exps = []
    for x in (c.get('experiencia') or [])[:8]:
        if not isinstance(x, dict):
            exps.append(f'- {x}')
            continue
        linea = f"- {x.get('cargo', '')} en {x.get('empresa', '')} ({x.get('desde', '')} – {x.get('hasta', '')})"
        detalle = [*(x.get('logros') or []), *(x.get('responsabilidades') or [])]
        if x.get('descripcion'):
            detalle.insert(0, x['descripcion'])
        if detalle:
            linea += ': ' + '; '.join(str(d) for d in detalle[:5])
        exps.append(linea)
    if exps:
        partes.append('Experiencia:\n' + '\n'.join(exps))
    edus = []
    for e in (c.get('educacion') or [])[:6]:
        if isinstance(e, dict):
            edus.append('- ' + ' · '.join(str(e[k]) for k in ('titulo', 'nivel', 'campo', 'area', 'institucion', 'hasta')
                                          if e.get(k)))
        else:
            edus.append(f'- {e}')
    if edus:
        partes.append('Estudios:\n' + '\n'.join(edus))
    habs = [h for h in (_texto(h) for h in c.get('habilidades') or []) if h]
    if habs:
        partes.append('Habilidades: ' + ', '.join(habs[:30]))
    idiomas = []
    for i in c.get('idiomas') or []:
        if isinstance(i, dict):
            idiomas.append(f"{i.get('idioma', '')} {i.get('nivel', '')}".strip())
        elif i:
            idiomas.append(str(i))
    if idiomas:
        partes.append('Idiomas: ' + ', '.join(idiomas))
    return '\n'.join(partes)[:limite]


def perfil_suficiente(c: Dict[str, Any]) -> bool:
    return bool(c.get('experiencia') or c.get('educacion') or c.get('habilidades') or c.get('resumen'))


def _lista_cadenas(valor: Any, maximo: int, largo_max: int = 60) -> List[str]:
    salida, vistos = [], set()
    for item in valor if isinstance(valor, list) else []:
        t = re.sub(r'\s+', ' ', str(item or '')).strip(' .,-;:"\'')
        if not (3 <= len(t) <= largo_max) or t.lower() in vistos:
            continue
        vistos.add(t.lower())
        salida.append(t)
        if len(salida) >= maximo:
            break
    return salida


# ---------------------------------------------------------- qué buscar

def sugerir_cargos(candidato: Dict[str, Any], config: Dict[str, Any], router) -> Dict[str, Any]:
    """Devuelve {'cargos': [...], 'sinonimos': [...], 'generado_con': 'ia:prov/modelo'} o {} si no hay IA."""
    if not perfil_suficiente(candidato):
        return {}
    actuales = ', '.join(config.get('cargos') or []) or '(ninguno)'
    prompt = (
        f"PERFIL DEL CANDIDATO:\n{resumen_candidato(candidato)}\n\n"
        f"Cargos que el candidato ya escribió: {actuales}\n"
        f"País de búsqueda: {config.get('pais') or 'Colombia'}\n\n"
        f"Propón hasta {MAX_CARGOS_IA} títulos de cargo cortos (2 a 5 palabras, como aparecen en los portales) "
        "para buscar vacantes acordes a esta experiencia y estos estudios, distintos de los que ya escribió. "
        "Añade también hasta 6 sinónimos o variantes del título (incluye la versión en inglés si es común). "
        'Formato: {"cargos": ["..."], "sinonimos": ["..."]}'
    )
    try:
        r = router.generar_json('busqueda', prompt, sistema=_SISTEMA_BUSQUEDA, max_tokens=600)
    except AIError as exc:
        logger.info('Sin cargos sugeridos por IA: %s', exc)
        return {}
    datos = r.get('datos') if isinstance(r.get('datos'), dict) else {}
    ya = {c.lower() for c in config.get('cargos') or []}
    cargos = [c for c in _lista_cadenas(datos.get('cargos'), MAX_CARGOS_IA) if c.lower() not in ya]
    sinonimos = _lista_cadenas(datos.get('sinonimos'), 6)
    if not cargos and not sinonimos:
        return {}
    return {'cargos': cargos, 'sinonimos': sinonimos, 'generado_con': f"ia:{r['proveedor']}/{r['modelo']}"}


# ------------------------------------------------------- qué tan afín es

def evaluar_oferta_ia(job: Dict[str, Any], candidato: Dict[str, Any], router) -> Optional[Dict[str, Any]]:
    """Afinidad 0-100 según la IA, o None si no hay IA o la respuesta no es válida."""
    if not perfil_suficiente(candidato):
        return None
    requisitos = '\n'.join(f'- {r}' for r in (job.get('requisitos') or [])[:15])
    prompt = (
        f"VACANTE\nCargo: {job.get('titulo', '')}\nEmpresa: {job.get('empresa', '')}\n"
        f"Ubicación: {job.get('ciudad') or job.get('ubicacion') or ''} · Modalidad: {job.get('modalidad') or ''}\n"
        f"Descripción:\n{str(job.get('descripcion') or '')[:5000]}\n"
        + (f"Requisitos:\n{requisitos}\n" if requisitos else '') +
        f"\nPERFIL DEL CANDIDATO\n{resumen_candidato(candidato)}\n\n"
        "Evalúa qué tan bien encaja el candidato con la vacante según su experiencia y estudios. "
        "Afinidad de 0 a 100 (70+ = buena opción para postular; menos de 40 = no vale la pena). "
        '"recomendacion" debe ser "postular", "revisar" o "descartar". '
        'Formato: {"afinidad": 0, "recomendacion": "revisar", "fortalezas": ["..."], '
        '"brechas": ["..."], "resumen": "una frase"}'
    )
    try:
        r = router.generar_json('matching', prompt, sistema=_SISTEMA_EVALUACION, max_tokens=700)
    except AIError as exc:
        logger.info('Evaluación IA omitida: %s', exc)
        return None
    d = r.get('datos') if isinstance(r.get('datos'), dict) else {}
    try:
        afinidad = int(round(float(d.get('afinidad'))))
    except (TypeError, ValueError):
        return None
    afinidad = max(0, min(100, afinidad))
    rec = str(d.get('recomendacion') or '').strip().lower()
    if rec not in RECOMENDACIONES:
        rec = 'postular' if afinidad >= 70 else 'descartar' if afinidad < 40 else 'revisar'
    return {
        'afinidad': afinidad,
        'recomendacion': rec,
        'fortalezas': _lista_cadenas(d.get('fortalezas'), 5, 200),
        'brechas': _lista_cadenas(d.get('brechas'), 5, 200),
        'resumen': re.sub(r'\s+', ' ', str(d.get('resumen') or '')).strip()[:300],
        'generado_con': f"ia:{r['proveedor']}/{r['modelo']}",
    }


def combinar_puntaje(puntaje_reglas: int, evaluacion: Optional[Dict[str, Any]]) -> int:
    if not evaluacion:
        return puntaje_reglas
    return int(round((1 - PESO_IA) * puntaje_reglas + PESO_IA * evaluacion['afinidad']))
