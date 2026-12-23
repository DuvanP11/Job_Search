"""El agente de IA decide qué buscar y re-puntúa ofertas; Claude vía SDK oficial (sin red en las pruebas)."""
import json
from types import SimpleNamespace

import pytest

from autoapply import engine as engine_mod
from autoapply import ia_agente
from autoapply.adapters.base import ResultadoBusqueda
from autoapply.ai import AIError, AIRouter
from autoapply.ai.anthropic_provider import MIN_MAX_TOKENS, AnthropicProvider
from autoapply.engine import AutoApplyEngine
from autoapply.models import DEFAULT_PROFILE_CONFIG
from autoapply.security import validar_config_perfil
from autoapply.storage import Store, reset_store_for_tests
from tests.test_ai_router import Falso
from tests.test_documents import CAND


class RouterGuion:
    """Router falso: responde por tarea con el JSON indicado y registra los prompts."""

    def __init__(self, por_tarea=None, error=None):
        self.por_tarea, self.error, self.llamadas = por_tarea or {}, error, []

    def generar_json(self, tarea, prompt, sistema='', **kw):
        self.llamadas.append((tarea, prompt))
        if self.error:
            raise AIError(self.error)
        return {'texto': '', 'datos': self.por_tarea[tarea], 'proveedor': 'anthropic', 'modelo': 'claude-haiku-5-5'}


# ------------------------------------------------------------- sugerir_cargos

def test_sugerir_cargos_usa_el_perfil_y_filtra_basura():
    r = RouterGuion({'busqueda': {'cargos': ['Analista de BI', 'analista', 'x', 'Analista de BI', 42 * 'z' * 2],
                                  'sinonimos': ['BI Analyst']}})
    out = ia_agente.sugerir_cargos(CAND, {'cargos': ['Analista']}, r)
    assert out['cargos'] == ['Analista de BI']          # sin duplicados, sin los ya escritos, sin basura
    assert out['sinonimos'] == ['BI Analyst'] and out['generado_con'].startswith('ia:anthropic/')
    tarea, prompt = r.llamadas[0]
    assert tarea == 'busqueda' and 'Experiencia' in prompt


def test_sugerir_cargos_sin_ia_devuelve_vacio():
    assert ia_agente.sugerir_cargos(CAND, {}, RouterGuion(error='caído')) == {}
    assert ia_agente.sugerir_cargos({}, {}, RouterGuion({'busqueda': {'cargos': ['A b c']}})) == {}


# ---------------------------------------------------------- evaluar_oferta_ia

@pytest.mark.parametrize('datos,esperado', [
    ({'afinidad': 150, 'recomendacion': 'POSTULAR'}, (100, 'postular')),
    ({'afinidad': '35', 'recomendacion': 'quizás'}, (35, 'descartar')),
    ({'afinidad': 55}, (55, 'revisar')),
])
def test_evaluar_oferta_normaliza(datos, esperado):
    ev = ia_agente.evaluar_oferta_ia({'titulo': 'Analista', 'descripcion': 'SQL'}, CAND, RouterGuion({'matching': datos}))
    assert (ev['afinidad'], ev['recomendacion']) == esperado


def test_evaluar_oferta_respuesta_invalida_es_none():
    assert ia_agente.evaluar_oferta_ia({'titulo': 'A'}, CAND, RouterGuion({'matching': {'afinidad': 'alta'}})) is None
    assert ia_agente.evaluar_oferta_ia({'titulo': 'A'}, CAND, RouterGuion(error='x')) is None


def test_combinar_puntaje():
    assert ia_agente.combinar_puntaje(80, None) == 80
    assert ia_agente.combinar_puntaje(80, {'afinidad': 40}) == 60


# -------------------------------------------------------- integración motor

@pytest.fixture
def store(tmp_path):
    s = Store(data_dir=str(tmp_path), database_url='')
    reset_store_for_tests(s)
    yield s
    reset_store_for_tests(None)


class AdapterFalso:
    def __init__(self):
        self.configs = []

    def buscar(self, config):
        self.configs.append(config)
        return ResultadoBusqueda(ofertas=[
            {'titulo': 'Analista de BI', 'empresa': 'Acme', 'url': 'https://a.com/1',
             'descripcion': 'Buscamos analista con SQL y Power BI.', 'ciudad': 'Bogotá'},
        ])


def test_motor_usa_cargos_ia_y_repuntua_sin_tocar_excluyentes(store, monkeypatch):
    ad = AdapterFalso()
    monkeypatch.setattr(engine_mod, 'obtener_adapter', lambda p: ad)
    router = RouterGuion({'busqueda': {'cargos': ['Analista de BI'], 'sinonimos': []},
                          'matching': {'afinidad': 90, 'recomendacion': 'postular', 'resumen': 'Encaja.'}})
    cfg = {**DEFAULT_PROFILE_CONFIG, 'cargos': [], 'cargos_ia': True, 'matching_ia': True,
           'portales': ['fake'], 'ciudad': '', 'modalidades': []}
    r = AutoApplyEngine(store).descubrir('u', {'config': cfg}, dict(CAND), router=router)
    assert 'Analista de BI' in ad.configs[0]['cargos']
    assert r['cargos_ia']['cargos'] == ['Analista de BI']
    o = r['ofertas'][0]
    if o['matching']['apto']:
        assert o['matching']['ia']['afinidad'] == 90
        assert o['puntuacion'] == ia_agente.combinar_puntaje(o['matching']['puntaje_reglas'], {'afinidad': 90})
    else:  # una oferta no apta nunca se manda a la IA
        assert 'ia' not in o['matching'] and [t for t, _ in router.llamadas] == ['busqueda']


def test_motor_sin_flags_no_llama_a_la_ia(store, monkeypatch):
    monkeypatch.setattr(engine_mod, 'obtener_adapter', lambda p: AdapterFalso())
    router = RouterGuion(error='no debería llamarse')
    cfg = {**DEFAULT_PROFILE_CONFIG, 'cargos': ['Analista'], 'portales': ['fake']}
    AutoApplyEngine(store).descubrir('u', {'config': cfg}, dict(CAND), router=router)
    assert router.llamadas == []


def test_validacion_acepta_sin_cargos_si_la_ia_los_sugiere():
    base = {**DEFAULT_PROFILE_CONFIG, 'cargos': [], 'portales': ['elempleo']}
    assert any('cargo' in e for e in validar_config_perfil(base))
    assert not any('cargo' in e for e in validar_config_perfil({**base, 'cargos_ia': True}))


# ------------------------------------------------------ proveedor Anthropic

class ClienteFalso:
    def __init__(self, stop_reason='end_turn', texto='{"a": 1}', error=None):
        self.peticiones = []
        resp = SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type='thinking', thinking=''),
                                                                  SimpleNamespace(type='text', text=texto)])

        def crear(**kw):
            self.peticiones.append(kw)
            if error:
                raise error
            return resp
        self.messages = SimpleNamespace(create=crear)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=crear))


def test_anthropic_sin_temperature_y_con_margen_de_tokens():
    c = ClienteFalso()
    p = AnthropicProvider(modelo='claude-haiku-5-5', cliente=c)
    assert json.loads(p.generar('hola', sistema='s', json_mode=True, max_tokens=250, temperatura=0.7)) == {'a': 1}
    kw = c.peticiones[0]
    assert 'temperature' not in kw and kw['max_tokens'] == MIN_MAX_TOKENS
    assert kw['output_config'] == {'effort': 'low'} and 'JSON' in kw['system'] and 'fallbacks' not in kw


def test_anthropic_opus_activa_fallbacks():
    c = ClienteFalso()
    AnthropicProvider(modelo='claude-opus-5-6', cliente=c).generar('x')
    assert c.peticiones[0]['fallbacks'] == 'default' and c.peticiones[0]['betas']


@pytest.mark.parametrize('stop', ['refusal', 'max_tokens'])
def test_anthropic_stop_reasons_son_error(stop):
    with pytest.raises(AIError):
        AnthropicProvider(cliente=ClienteFalso(stop_reason=stop)).generar('x')


def test_anthropic_error_de_red_se_traduce():
    with pytest.raises(AIError):
        AnthropicProvider(cliente=ClienteFalso(error=RuntimeError('boom'))).generar('x')


def test_anthropic_sin_clave_no_configurado(monkeypatch):
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    monkeypatch.delenv('ANTHROPIC_AUTH_TOKEN', raising=False)
    assert AnthropicProvider().configurado() is False


def test_router_usa_claude_como_respaldo():
    r = AIRouter(proveedores={'ollama': Falso('ollama', error='caído'),
                              'anthropic': AnthropicProvider(cliente=ClienteFalso(texto='ok'))})
    assert r.generar('busqueda', 'x')['proveedor'] == 'anthropic'
