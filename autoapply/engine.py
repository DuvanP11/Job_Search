#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Motor de descubrimiento y evaluación."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List

from .adapters import obtener_adapter
from . import ia_agente
from .dedupe import buscar_duplicado, marcar_historial, ya_postulado
from .jobs import normalizar_job
from .models import ESTADOS
from .matching import evaluar_compatibilidad
from .storage import get_store, huella_job

logger = logging.getLogger(__name__)


class AutoApplyEngine:
    def __init__(self, store=None):
        self.store = store or get_store()

    def _router(self, user_id, router=None):
        if router is not None:
            return router
        from .ai import router_para_usuario
        return router_para_usuario(self.store, user_id)

    def descubrir(self, user_id: Any, profile: Dict[str, Any],
                  candidate: Dict[str, Any], router=None) -> Dict[str, Any]:
        config = dict(profile.get('config') or {})
        portales = config.get('portales') or []
        nuevas = []
        errores = []
        advertencias = []
        cargos_ia: Dict[str, Any] = {}
        usa_ia = config.get('cargos_ia') or config.get('matching_ia')
        router = self._router(user_id, router) if usa_ia else None

        # La IA propone cargos según tu experiencia y estudios; se suman a los tuyos.
        if config.get('cargos_ia'):
            cargos_ia = ia_agente.sugerir_cargos(candidate, config, router)
            if cargos_ia:
                config['cargos'] = list(dict.fromkeys([*(config.get('cargos') or []), *cargos_ia['cargos']]))
                config['sinonimos'] = list(dict.fromkeys([*(config.get('sinonimos') or []),
                                                          *cargos_ia['sinonimos']]))
                advertencias.append('Cargos sugeridos por IA: ' + (', '.join(cargos_ia['cargos']) or '—'))
            elif not config.get('cargos'):
                errores.append('No hay cargos configurados y la IA no pudo sugerirlos '
                               '(revisa tu perfil profesional y la configuración de IA).')
            profile = {**profile, 'config': config}
        evaluaciones_ia = 0

        for portal in portales:
            adapter = obtener_adapter(portal)
            if not adapter:
                errores.append(f'No hay adaptador para {portal}')
                continue
            try:
                resultado = adapter.buscar(config)
                for oferta in resultado.ofertas:
                    oferta = normalizar_job(oferta, portal)
                    if ya_postulado(oferta, self.store, user_id):
                        continue
                    duplicado = buscar_duplicado(oferta, self.store, user_id)
                    if duplicado:
                        continue
                    match = evaluar_compatibilidad(oferta, profile, candidate)
                    oferta['filtros'] = match['filtros']
                    oferta['puntuacion'] = match['score']
                    oferta['scoring'] = {'total': match['score'], 'razones': match['explicacion']}
                    oferta['matching'] = {k: match[k] for k in
                                          ('confianza', 'apto', 'excluyentes', 'requisitos', 'explicacion')}
                    # La IA solo re-puntúa ofertas que YA pasaron excluyentes y filtros.
                    if (config.get('matching_ia') and match['apto']
                            and evaluaciones_ia < ia_agente.MAX_EVALUACIONES_POR_BUSQUEDA):
                        ev = ia_agente.evaluar_oferta_ia(oferta, candidate, router)
                        evaluaciones_ia += 1
                        if ev:
                            oferta['matching']['ia'] = ev
                            oferta['matching']['puntaje_reglas'] = match['score']
                            oferta['puntuacion'] = ia_agente.combinar_puntaje(match['score'], ev)
                            oferta['scoring'] = {
                                'total': oferta['puntuacion'],
                                'razones': [*match['explicacion'],
                                            f"IA ({ev['generado_con']}): afinidad {ev['afinidad']}/100, "
                                            f"recomienda {ev['recomendacion']}. {ev['resumen']}".strip()]}
                    oferta['status'] = 'en_evaluacion' if match['apto'] else 'descartada'
                    guardado = marcar_historial(oferta, self.store, user_id, oferta['status'])
                    nuevas.append(guardado)
                errores.extend(resultado.errores)
                advertencias.extend(resultado.advertencias)
            except Exception as exc:  # noqa: BLE001
                logger.error('Error descubriendo en %s: %s', portal, exc)
                errores.append(str(exc))

        return {
            'nuevas': len(nuevas),
            'ofertas': nuevas,
            'errores': errores,
            'advertencias': advertencias,
            'cargos_ia': cargos_ia,
            'timestamp': datetime.now(timezone.utc).isoformat(),
        }

    def listar(self, user_id: Any, status: str = None, portal: str = None,
               limit: int = 100) -> List[Dict[str, Any]]:
        def filtrar(r):
            if status and r.get('status') != status:
                return False
            if portal and r.get('portal') != portal:
                return False
            return True
        return self.store.list('jobs', user_id, where=filtrar, limit=limit)

    def obtener(self, user_id: Any, job_id: str) -> Dict[str, Any]:
        return self.store.get('jobs', user_id, job_id)

    def actualizar_estado(self, user_id: Any, job_id: str, status: str,
                          motivo: str = '') -> Dict[str, Any]:
        def fn(actual):
            actual['status'] = status
            if motivo:
                actual['motivo_cambio'] = motivo
            actual['historial_cambios'] = actual.get('historial_cambios') or []
            actual['historial_cambios'].append({
                'fecha': datetime.now(timezone.utc).isoformat(),
                'estado': status,
                'motivo': motivo,
            })
            return actual
        return self.store.mutate('jobs', user_id, job_id, fn)

    def preparar_postulacion(self, user_id: Any, job_id: str, candidato: Dict[str, Any],
                             credenciales: Dict[str, Any] = None) -> Dict[str, Any]:
        job = self.store.get('jobs', user_id, job_id)
        if not job:
            return {'error': 'Oferta no encontrada'}
        adapter = obtener_adapter(job.get('portal'))
        if not adapter:
            return {'error': 'Sin adaptador para este portal'}
        prep = adapter.preparar(job, candidato, credenciales)
        self.actualizar_estado(user_id, job_id, 'pendiente_revision',
                               'Preparado para revisión')
        return {
            'job': job,
            'preparacion': {
                'listo': prep.listo_para_postular,
                'requiere_captcha': prep.requiere_captcha,
                'requiere_mfa': prep.requiere_mfa,
                'requiere_login': prep.requiere_login,
                'requiere_intervencion': prep.requiere_intervencion,
                'campos_faltantes': prep.campos_faltantes,
                'acciones_humano': prep.acciones_humano,
                'mensaje': prep.mensaje,
            },
            'estados': ESTADOS,
        }

    def marcar_como_postulado(self, user_id: Any, job_id: str, confirmado: bool = False,
                              evidencia: str = '') -> Dict[str, Any]:
        status = 'postulacion_confirmada' if confirmado else 'enviada_sin_confirmacion'
        motivo = 'Marcado manualmente como postulado' if not evidencia else f'Marcado con evidencia: {evidencia[:200]}'
        return self.actualizar_estado(user_id, job_id, status, motivo)

    def estadisticas(self, user_id: Any) -> Dict[str, Any]:
        ofertas = self.store.list('jobs', user_id)
        total = len(ofertas)
        por_estado = {}
        por_portal = {}
        for oferta in ofertas:
            e = oferta.get('status', 'desconocido')
            por_estado[e] = por_estado.get(e, 0) + 1
            p = oferta.get('portal', 'otro')
            por_portal[p] = por_portal.get(p, 0) + 1
        estados_postulado = ['enviada_sin_confirmacion', 'postulacion_confirmada']
        postuladas = sum(por_estado.get(e, 0) for e in estados_postulado)

        # Postulaciones de hoy (UTC), leídas del historial de cada oferta.
        hoy = datetime.now(timezone.utc).date()
        postuladas_hoy = 0
        for oferta in ofertas:
            if oferta.get('status') not in estados_postulado:
                continue
            historial = oferta.get('historial_cambios') or []
            marcas = [h.get('fecha') for h in historial
                      if h.get('estado') in estados_postulado and h.get('fecha')]
            marca = marcas[-1] if marcas else oferta.get('updated_at')
            try:
                if marca and datetime.fromisoformat(str(marca).replace('Z', '+00:00')).date() == hoy:
                    postuladas_hoy += 1
            except (TypeError, ValueError):
                continue

        return {
            'total': total,
            'postuladas': postuladas,
            'postuladas_hoy': postuladas_hoy,
            'pendientes': por_estado.get('pendiente_revision', 0) + por_estado.get('lista_para_postular', 0),
            'descartadas': por_estado.get('descartada', 0),
            'por_estado': por_estado,
            'por_portal': por_portal,
        }
