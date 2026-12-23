import streamlit as st
import pandas as pd
import plotly.graph_objects as go
from io import BytesIO
from datetime import datetime, date, timezone, timedelta

BR_TZ = timezone(timedelta(hours=-3))
from PIL import Image
import json
import math
import os
import re
import unicodedata
import gc
import threading
import base64
import time
import pickle
import uuid
import sys
import ctypes
from html import escape as _esc

icone = Image.open(os.path.join(os.path.dirname(__file__), "logo-corsan-att.png"))
# ---------------------------------------------------------------------------
# Configuracao da pagina
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="HOP",
    page_icon=icone,
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Devolver memoria ao servidor
# ---------------------------------------------------------------------------
# No Streamlit Cloud (Linux) o Python libera a memoria das telas ja
# desenhadas, mas o sistema nao a pega de volta: ela fica reservada no
# processo e soma no limite do app. Aqui, de tempos em tempos, recolhemos o
# que sobrou das execucoes anteriores e devolvemos a sobra ao sistema
# (malloc_trim). Em Windows/Mac so roda o gc.collect.
LIMPEZA_MEMORIA_SEG = 15  # no maximo uma limpeza a cada 15s (todas as sessoes)


@st.cache_resource
def _estado_limpeza_memoria():
    """Compartilhado entre as sessoes: hora da ultima limpeza e uma trava."""
    return {"ultima": 0.0, "trava": threading.Lock()}


def liberar_memoria(forcar=False):
    """Recolhe o lixo do Python e devolve a memoria livre ao sistema."""
    est = _estado_limpeza_memoria()
    if not forcar and time.time() - est["ultima"] < LIMPEZA_MEMORIA_SEG:
        return
    if not est["trava"].acquire(blocking=False):
        return  # outra sessao ja esta limpando agora
    try:
        gc.collect()
        if sys.platform.startswith("linux"):
            try:
                ctypes.CDLL("libc.so.6").malloc_trim(0)
            except Exception:
                pass
        est["ultima"] = time.time()
    finally:
        est["trava"].release()


def _pesa_na_memoria(v):
    """Tabela, coluna, grafico, ou um conjunto de tabelas (ex.: distribution)."""
    if isinstance(v, (pd.DataFrame, pd.Series, pd.Index, go.Figure)):
        return True
    if isinstance(v, dict):
        v = v.values()
    elif not isinstance(v, (list, tuple)):
        return False
    return any(isinstance(x, (pd.DataFrame, pd.Series, go.Figure)) for x in v)


def soltar_tela(variaveis):
    """Apaga as tabelas e os graficos de uma tela que ja foi desenhada.

    O Streamlit guarda para sempre a funcao de cada botao (on_click), e a funcao
    segura todas as variaveis da tela em que nasceu. Como cada OS da fila tem os
    seus botoes, cada OS trabalhada deixava uma tela inteira presa na memoria,
    ate o app bater no limite e cair. As funcoes dos botoes nao usam essas
    tabelas (recebem tudo por args), entao apagar aqui nao muda nada na tela.
    """
    for nome in [k for k, v in list(variaveis.items()) if _pesa_na_memoria(v)]:
        variaveis.pop(nome, None)


# ---------------------------------------------------------------------------
# Relatorio salvo de cada pessoa (para o HOP nao voltar sozinho a tela inicial)
# ---------------------------------------------------------------------------
# O relatorio enviado ficava so na memoria da sessao. Quando a conexao cai
# (notebook hiberna, VPN/Wi-Fi oscila, aba parada muito tempo) ou o app
# reinicia, o Streamlit abre uma sessao nova e vazia, e a pessoa voltava para
# a tela de upload sem aviso. Agora cada envio e salvo em disco com um codigo
# aleatorio que fica no endereco da pagina (?r=...). Uma sessao nova com esse
# codigo reabre o mesmo relatorio. Cada pessoa continua com o seu proprio
# relatorio; nada e compartilhado.
RELATORIOS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "relatorios_sessao")
RELATORIO_VALIDADE_H = 12  # depois disso o salvo e apagado (relatorio velho nao volta)
_CHAVES_RELATORIO = ("df_loaded", "df_encerradas", "col_encerramento",
                     "relatorio_id", "relatorio_carregado_em", "relatorio_msg")


def _codigo_relatorio():
    """Codigo do relatorio salvo que esta no endereco (None se nao tem)."""
    cod = str(st.query_params.get("r", ""))
    return cod if re.fullmatch(r"[0-9a-f]{16}", cod) else None


def _arquivo_encerradas(cod):
    """Arquivo com as OS encerradas do relatorio (separado do principal)."""
    return os.path.join(RELATORIOS_DIR, f"{cod}.enc.pkl")


def ajustar_encerradas():
    """As OS encerradas pesam na memoria e so o painel admin usa: ficam em disco
    e so entram na memoria de quem esta como admin. Ao sair do admin, saem dela.
    Se nao deu para gravar em disco, continuam na memoria (nada se perde)."""
    cod = _codigo_relatorio()
    if not cod or st.session_state.get("df_loaded") is None:
        return
    caminho = _arquivo_encerradas(cod)
    na_memoria = st.session_state.get("df_encerradas") is not None
    if st.session_state.get("is_admin"):
        if not na_memoria and os.path.exists(caminho):
            try:
                with open(caminho, "rb") as f:
                    st.session_state["df_encerradas"] = pickle.load(f)
            except Exception:
                pass  # a aba Encerradas mostra o aviso "Sem dados de encerradas"
    elif na_memoria and os.path.exists(caminho):
        st.session_state["df_encerradas"] = None


def salvar_relatorio_sessao():
    """Grava em disco o relatorio desta pessoa e poe o codigo no endereco."""
    try:
        os.makedirs(RELATORIOS_DIR, exist_ok=True)
        cod = _codigo_relatorio() or uuid.uuid4().hex[:16]
        dados = {k: st.session_state.get(k) for k in _CHAVES_RELATORIO}
        # Encerradas em arquivo separado: so o admin le (ver ajustar_encerradas)
        df_enc = dados.pop("df_encerradas")
        if df_enc is not None and not df_enc.empty:
            tmp_enc = os.path.join(RELATORIOS_DIR, f"{cod}.enc.tmp")
            with open(tmp_enc, "wb") as f:
                pickle.dump(df_enc, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp_enc, _arquivo_encerradas(cod))
        tmp = os.path.join(RELATORIOS_DIR, f"{cod}.tmp")
        with open(tmp, "wb") as f:
            pickle.dump(dados, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, os.path.join(RELATORIOS_DIR, f"{cod}.pkl"))
        st.query_params["r"] = cod
        # Limpa os salvos vencidos (de todo mundo) para nao encher o disco
        limite = time.time() - RELATORIO_VALIDADE_H * 3600
        for nome in os.listdir(RELATORIOS_DIR):
            caminho = os.path.join(RELATORIOS_DIR, nome)
            try:
                if os.path.getmtime(caminho) < limite:
                    os.remove(caminho)
            except OSError:
                pass
    except Exception:
        pass  # sem disco o HOP segue funcionando como antes


def restaurar_relatorio_sessao():
    """Sessao nova (conexao caiu / app reiniciou): reabre o relatorio salvo."""
    if st.session_state.get("df_loaded") is not None:
        return
    cod = _codigo_relatorio()
    if not cod:
        return
    caminho = os.path.join(RELATORIOS_DIR, f"{cod}.pkl")
    try:
        if time.time() - os.path.getmtime(caminho) > RELATORIO_VALIDADE_H * 3600:
            return
        with open(caminho, "rb") as f:
            dados = pickle.load(f)
    except Exception:
        return
    for k in _CHAVES_RELATORIO:
        if k in dados:
            st.session_state[k] = dados[k]


restaurar_relatorio_sessao()

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
AUDIT_FILE = "audit_log.json"
ABSENCE_FILE = "absence_config.json"
# Dono fixo de cada OS redistribuida ("Distribuir para todos"), para a OS nao
# trocar de colaborador a cada nova extracao carregada.
REDIST_FILE = "redistribuicao.json"
UPLOAD_DIR = "uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)

# ---------------------------------------------------------------------------
# Visual: design system (assets/hub.css) e navegacao em pilula (assets/hub_nav.js)
# ---------------------------------------------------------------------------
_ASSETS = os.path.join(os.path.dirname(__file__), "assets")
# Mini tela de carregamento padrao: aparece sozinha sempre que o Streamlit esta
# processando um clique (status "Stop" no topo ou elementos ainda desatualizados).
# So surge depois de 0,3 s, para cliques rapidos nao piscarem a tela.
HUB_LOADER_CSS = """
.hub-loader {
    position: fixed;
    inset: 0;
    z-index: 999994;
    display: flex;
    align-items: center;
    justify-content: center;
    background: rgba(238, 244, 253, 0.7);
    backdrop-filter: blur(6px);
    -webkit-backdrop-filter: blur(6px);
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transition: opacity 0.15s ease, visibility 0s linear 0.15s;
}
body:has([data-testid="stStatusWidget"]) .hub-loader,
body:has([data-stale="true"]) .hub-loader {
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
    transition: opacity 0.2s ease 0.3s, visibility 0s linear 0.3s;
}
.hub-loader__card {
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 18px 26px;
    border-radius: 18px;
    background: #FFFFFF;
    border: 1px solid rgba(22, 32, 63, 0.14);
    box-shadow: 0 14px 32px rgba(22, 32, 63, 0.133);
    color: #16203F;
    font-size: 15px;
    font-weight: 600;
}
.hub-loader__anel {
    width: 26px;
    height: 26px;
    border-radius: 50%;
    border: 3px solid rgba(53, 185, 166, 0.18);
    border-top-color: #35B9A6;
    animation: hubLoaderGira 0.8s linear infinite;
}
@keyframes hubLoaderGira { to { transform: rotate(360deg); } }
"""
# Card "ice" (cidade mais atrasada): no tema claro segue o padrao dos outros
# cards (branco, borda e icone em azul), definido no hub.css.
HUB_LOADER_HTML = ('<div class="hub-loader"><div class="hub-loader__card">'
                   '<div class="hub-loader__anel"></div>Carregando...</div></div>')
# Na carga do relatorio (tela inicial e primeira distribuicao) a mini tela nao
# aparece: ali quem aparece e a tela "Carregando relatorio".
if st.session_state.get("df_loaded") is None or "_carregando_desde" in st.session_state:
    HUB_LOADER_CSS += "\n.hub-loader { display: none !important; }\n"
with open(os.path.join(_ASSETS, "hub.css"), encoding="utf-8") as _f:
    st.markdown(f"<style>{_f.read()}{HUB_LOADER_CSS}</style>{HUB_LOADER_HTML}", unsafe_allow_html=True)
with open(os.path.join(_ASSETS, "hub_nav.js"), encoding="utf-8") as _f:
    _HUB_NAV_JS = _f.read()
# Ponte do botao "Abrir SCAE" (fila de analise): o clique no link abre o SCAE
# numa aba nova, copia o nº da ligacao e aperta o botao escondido que marca o
# inicio do tempo no HOP. Fica no documento todo; registrado uma vez so.
# (Nomes novos - scaeaba_ / __hubScaeAba - de proposito: uma pagina do HOP que
# ficou aberta com o teste antigo da "janela do SCAE" ainda tem aquele codigo
# registrado; com os nomes novos ele nao acha mais o botao e o link volta a
# abrir numa aba nova, sem precisar recarregar a pagina.)
_SCAE_JS = """
(function () {
  if (window.__hubScaeAba) return;
  window.__hubScaeAba = true;
  function iniciar(ev) {
    var link = ev.target.closest('[class*="st-key-scaeaba_"] a');
    if (!link) return;
    var caixa = link.closest('[class*="st-key-scaeaba_"]');
    var m = /st-key-scaeaba_([A-Za-z0-9]+)_([A-Za-z0-9]*)/.exec(caixa.className);
    if (!m) return;
    if (m[2] && navigator.clipboard) { navigator.clipboard.writeText(m[2]).catch(function () {}); }
    var btn = document.querySelector('.st-key-iniciar_' + m[1] + ' button');
    if (btn) { setTimeout(function () { btn.click(); }, 50); }
  }
  // Clique normal, clique com o botao do meio (auxclick) e botao direito
  // ("Abrir em nova guia"): todos marcam o inicio do tempo
  document.addEventListener('click', iniciar, true);
  document.addEventListener('auxclick', function (ev) { if (ev.button === 1) iniciar(ev); }, true);
  document.addEventListener('contextmenu', iniciar, true);
})();
"""
# Grafico do Tramite: com o mouse em cima de um dia, a bolinha daquele dia
# cresce e fica no azul da faixa (o Plotly nao tem esse efeito pronto). Um
# circulo maior e desenhado por cima do ponto e some quando o mouse sai.
_TRAMITE_JS = """
(function () {
  if (window.__hubTramiteHover) return;
  window.__hubTramiteHover = true;
  var NS = 'http://www.w3.org/2000/svg';
  function limpar(gd) {
    gd.querySelectorAll('circle.hub-ponto-hover').forEach(function (c) { c.remove(); });
  }
  function marcar(gd, ev) {
    limpar(gd);
    var p = (ev.points || []).filter(function (q) {
      return q.data && q.data.customdata && String(q.data.mode || '').indexOf('markers') >= 0;
    })[0];
    if (!p) return;
    var grupos = gd.querySelectorAll('.scatterlayer .trace');
    var tr = null;
    grupos.forEach(function (g) {
      var d = g.__data__;
      if (d && d[0] && d[0].trace && d[0].trace.index === p.curveNumber) tr = g;
    });
    if (!tr) return;
    var el = tr.querySelectorAll('.points path.point')[p.pointNumber];
    if (!el) return;
    // desenha na camada de cima (a mesma da caixinha do mouse), senao a
    // caixinha cobre a bolinha
    var hl = gd.querySelector('.hoverlayer');
    var svg = hl ? hl.ownerSVGElement : null;
    if (!svg) return;
    var rp = el.getBoundingClientRect(), rs = svg.getBoundingClientRect();
    var c = document.createElementNS(NS, 'circle');
    c.setAttribute('class', 'hub-ponto-hover');
    c.setAttribute('cx', rp.left + rp.width / 2 - rs.left);
    c.setAttribute('cy', rp.top + rp.height / 2 - rs.top);
    c.setAttribute('r', '6');
    c.setAttribute('style', 'fill:#122C8C;stroke:#FFFFFF;stroke-width:3px;pointer-events:none;'
      + 'transition:r .15s ease;filter:drop-shadow(0 3px 6px rgba(6,16,74,.45))');
    svg.appendChild(c);
    requestAnimationFrame(function () { c.setAttribute('r', '9'); });
  }
  function ligar() {
    document.querySelectorAll('[class*="st-key-chart_tramite_"] .js-plotly-plot').forEach(function (gd) {
      if (gd.__hubHover || typeof gd.on !== 'function') return;
      gd.__hubHover = true;
      gd.on('plotly_hover', function (ev) { marcar(gd, ev); });
      gd.on('plotly_unhover', function () { limpar(gd); });
    });
  }
  setInterval(ligar, 800);
})();
"""
# Filtros congelados no topo (ver hub.css): mede quanto da faixa azul sobe
# antes da caixa de filtros encostar no topo, e onde as abas do admin param.
# A altura da marca muda com a largura da tela, por isso e medida aqui.
_FILTROS_JS = """
(function () {
  if (window.__hubFiltrosFixos) return;
  window.__hubFiltrosFixos = true;
  var FOLGA = 0;  // a parte presa comeca exatamente na linha da caixa de filtros
  function ajustar() {
    var topo = document.querySelector('.st-key-hub-topo');
    var filtros = topo && topo.querySelector('.st-key-hub-filtros');
    if (!filtros) return;
    var caixa = topo.parentElement;
    var abas = Array.prototype.find.call(
      document.querySelectorAll('.st-key-hub-abas [role="tablist"]'),
      function (a) { return !a.closest('[data-testid="stTabPanel"]'); });
    // mede tudo no lugar natural (sem o sticky, por um instante, sem piscar):
    // medido ja congelado, um valor errado ficaria preso
    var soltos = abas ? [caixa, abas] : [caixa];
    soltos.forEach(function (el) { el.style.position = 'static'; });
    var rc = caixa.getBoundingClientRect(), rf = filtros.getBoundingClientRect();
    var ra = abas ? abas.getBoundingClientRect() : null;
    soltos.forEach(function (el) { el.style.position = ''; });
    var raiz = document.documentElement.style;
    var t = -Math.round(rf.top - rc.top - FOLGA);
    raiz.setProperty('--hub-fixo-topo', t + 'px');
    if (ra) raiz.setProperty('--hub-fixo-abas', Math.round(t + ra.top - rc.top) + 'px');
  }
  setInterval(ajustar, 800);
  window.addEventListener('resize', ajustar);
})();
"""
JS_OK = True
try:
    st.html(f'<span class="hub-js-anchor"></span><script>{_HUB_NAV_JS}\n{_SCAE_JS}\n{_TRAMITE_JS}\n{_FILTROS_JS}</script>',
            unsafe_allow_javascript=True)
except TypeError:
    JS_OK = False  # Streamlit antigo sem JS no st.html: a aba ativa segue pintada so pelo CSS

# ---------------------------------------------------------------------------
# MAPEAMENTO DE ZONAS POR COLABORADOR
# Preencha as zonas de cada colaborador abaixo.
# Exemplo: "Nome": [1, 2, 3, 10, 15]
# ---------------------------------------------------------------------------
# Nova divisao por TIPO + ZONA (planilha Divisao_OS_Dez2026_v2, aplicada em
# 21/12/2026). Cada tipo de servico (codigo do SCAE) tem um dono:
#   - texto: fila unica estadual (a pessoa recebe esse tipo de todas as cidades)
#   - dicionario {pessoa: [zonas]}: o tipo e dividido por zona entre as pessoas
# Priscila saiu do grupo. Thauane voltou (Erro de Leitura). "RECRUTA" e um
# coringa (usuario novo ainda sem pessoa definida).
ALEXANDRE = "ALEXANDRE PEDROSO LOPES"
AMANDA = "AMANDA BARCELLOS"
CLEVER = "CLEVER FANFA SARMENTO JUNIOR"
KEVIN = "KEVIN SANSONOVICK MELLO"
RECRUTA = "RECRUTA"

# Retificacao de Fatura - Erro de Leitura (106008): por regional inteira.
# Mayara = Leste + Oeste; Thauane = Central + Norte + Sul.
ZONAS_ERRO_LEITURA = {
    "MAYARA AMARAL DORNELLES": [  # Leste + Oeste
        4, 5, 7, 22, 25, 26, 29, 31, 33, 36, 39, 42, 45, 46, 52, 55, 57, 62, 63, 70, 82, 94, 96,
        97, 99, 101, 102, 110, 115, 122, 130, 132, 143, 145, 155, 159, 160, 162, 163, 173, 182,
        185, 186, 187, 188, 189, 190, 191, 192, 194, 199, 201, 202, 208, 210, 224, 225, 226, 227,
        229, 230, 231, 233, 239, 242, 245, 256, 257, 263, 272, 279, 293, 294, 296, 298, 409,
        411, 414, 415, 426, 430, 433, 438, 441, 442, 443, 452, 461
    ],
    # FERIAS THAUANE (desde 22/12/2026) - INICIO
    # As zonas dela foram divididas por regional: Eliana = Norte, Pedro = Central,
    # Hellen = Sul. QUANDO ELA VOLTAR: tire o '# ' do bloco da Thauane, apague os
    # tres blocos de baixo e faca o mesmo na DIVISAO_POR_REGIONAL (procure por
    # FERIAS THAUANE).
    # "THAUANE REBELLO GARIN": [  # Central + Norte + Sul
    #     1, 2, 6, 8, 9, 10, 11, 12, 13, 14, 15, 17, 18, 19, 20, 21, 23, 24, 27, 28, 30, 32, 34,
    #     35, 37, 38, 40, 41, 43, 44, 47, 48, 49, 50, 51, 53, 54, 56, 58, 59, 60, 61, 64, 65, 66,
    #     67, 68, 69, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 83, 84, 85, 86, 87, 88, 89, 90,
    #     91, 92, 93, 95, 98, 100, 103, 104, 105, 106, 107, 108, 109, 111, 113, 114, 116, 117,
    #     118, 119, 120, 121, 123, 124, 125, 127, 128, 129, 131, 133, 135, 136, 137, 138, 139,
    #     140, 141, 144, 146, 147, 148, 149, 150, 151, 152, 153, 154, 156, 157, 158, 161, 164,
    #     165, 166, 167, 168, 169, 170, 171, 174, 175, 176, 177, 178, 179, 180, 181, 184, 193,
    #     195, 196, 197, 198, 200, 204, 205, 206, 207, 209, 211, 212, 213, 214, 215, 216, 217,
    #     218, 219, 220, 221, 222, 223, 228, 232, 235, 236, 237, 238, 240, 241, 248, 249, 250,
    #     251, 258, 261, 262, 269, 270, 275, 276, 277, 280, 281, 283, 284, 285, 286, 289, 292,
    #     295, 297, 299, 311, 403, 404, 405, 406, 408, 410, 412, 413, 416, 418, 419, 420, 421,
    #     422, 423, 425, 429, 432, 435, 439, 444, 445, 446, 447, 449, 451, 455, 458, 460, 463,
    #     465, 466, 467, 468, 490, 491, 497, 498, 499
    # ],
    "ELIANA CATARINA BALOK CHAGAS": [  # Norte (ferias da Thauane)
        6, 8, 10, 17, 18, 21, 23, 32, 35, 37, 43, 49, 50, 58, 61, 67, 74, 75, 76, 77, 78, 80,
        84, 86, 89, 90, 91, 93, 95, 98, 103, 104, 109, 111, 113, 117, 120, 121, 123, 124, 125,
        128, 133, 135, 136, 139, 140, 141, 144, 147, 150, 151, 158, 168, 170, 171, 175, 176,
        193, 197, 200, 207, 211, 212, 214, 215, 216, 219, 235, 237, 238, 240, 251, 262, 270,
        280, 289, 295, 297, 299, 405, 408, 412, 413, 418, 419, 420, 421, 429, 435, 445, 447,
        449, 451, 455, 458, 460, 491, 499
    ],
    "PEDRO ARTHUR ALVES DE FREITAS": [  # Central (ferias da Thauane)
        1, 2, 13, 15, 20, 28, 30, 40, 41, 48, 51, 53, 59, 60, 65, 71, 73, 79, 87, 88, 105, 107,
        108, 116, 119, 127, 138, 146, 148, 149, 154, 161, 164, 166, 174, 177, 178, 179, 180,
        204, 206, 213, 217, 218, 220, 232, 236, 241, 248, 250, 261, 269, 284, 286, 406, 410,
        422, 425, 432, 467, 468, 490, 497, 498
    ],
    "HELLEN SCHIMIDT DIAS": [  # Sul (ferias da Thauane)
        9, 11, 12, 14, 19, 24, 27, 34, 38, 44, 47, 54, 56, 64, 66, 68, 69, 72, 81, 83, 85, 92,
        100, 106, 114, 118, 129, 131, 137, 152, 153, 156, 157, 165, 167, 169, 181, 184, 195,
        196, 198, 205, 209, 221, 222, 223, 228, 249, 258, 275, 276, 277, 281, 283, 285, 292,
        311, 403, 404, 416, 423, 439, 444, 446, 463, 465, 466
    ],
    # FERIAS THAUANE - FIM
}

# Retificacao de Fatura geral (106006): Pedro = Norte + Central + Imbe,
# Balneario Pinhal e Arroio do Sal; Hellen = Sul + Oeste + Guaiba,
# Cachoeirinha, Tramandai e Torres; Eliana = demais cidades do Leste.
ZONAS_RETIFICACAO = {
    "PEDRO ARTHUR ALVES DE FREITAS": [  # Norte + Central + 3 do Leste
        1, 2, 6, 8, 10, 11, 13, 15, 17, 18, 20, 21, 23, 24, 28, 30, 32, 35, 37, 40, 41, 43, 48,
        49, 50, 51, 53, 58, 59, 60, 61, 65, 66, 67, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 83,
        84, 86, 87, 88, 89, 90, 91, 93, 95, 98, 103, 104, 105, 107, 108, 109, 111, 113, 116,
        117, 118, 119, 120, 121, 123, 124, 125, 127, 128, 133, 135, 136, 137, 138, 139, 140,
        141, 144, 146, 147, 148, 149, 150, 151, 154, 155, 158, 161, 164, 166, 167, 168, 170,
        171, 174, 175, 176, 177, 178, 179, 180, 193, 197, 200, 204, 206, 207, 211, 212, 213,
        214, 215, 216, 217, 218, 219, 220, 223, 232, 235, 236, 237, 238, 240, 241, 248, 250,
        251, 261, 262, 269, 270, 272, 276, 280, 284, 286, 289, 295, 297, 299, 405, 406, 408,
        410, 412, 413, 414, 418, 419, 420, 421, 422, 425, 429, 432, 435, 445, 447, 449, 451,
        455, 458, 460, 465, 467, 468, 490, 491, 497, 498, 499
    ],
    "HELLEN SCHIMIDT DIAS": [  # Sul + Oeste + 4 do Leste
        4, 5, 9, 12, 14, 19, 22, 25, 26, 27, 29, 31, 33, 34, 36, 38, 39, 42, 44, 47, 52, 54, 55,
        56, 62, 63, 64, 68, 69, 70, 81, 85, 92, 94, 97, 99, 100, 101, 102, 106, 110, 114, 115,
        122, 129, 130, 131, 152, 153, 156, 157, 159, 160, 162, 163, 165, 169, 173, 181, 182,
        184, 185, 186, 188, 189, 190, 191, 192, 194, 195, 196, 198, 199, 201, 202, 205, 208, 209,
        221, 222, 224, 226, 227, 228, 229, 230, 231, 233, 242, 249, 256, 257, 258, 275, 277,
        279, 281, 283, 285, 292, 293, 296, 311, 403, 404, 409, 411, 416, 423, 426, 433, 438,
        439, 441, 442, 443, 444, 446, 452, 461, 463, 466
    ],
    "ELIANA CATARINA BALOK CHAGAS": [  # Leste (demais cidades)
        7, 45, 46, 57, 82, 96, 132, 143, 145, 187, 210, 225, 239, 245, 263, 294, 298, 415, 430
    ],
}

# Transferencia de Debitos para outra Ligacao nao tem codigo conhecido na
# extracao: e reconhecida pelo nome (ver codigos_roteamento).
COD_TRANSFERENCIA = "TRANSFERENCIA_DEBITOS"

DIVISAO_TIPOS = {
    "106009": AMANDA,              # Retificacao de Fatura - Vazamento
    "206006": KEVIN,               # Retificacao de Fatura - Disp Esgoto
    "106004": KEVIN,               # Cancelamento Fatura - Cobranca Indevida
    "106003": RECRUTA,             # Verificacao de Consumo - Faturamento
    "148001": RECRUTA,             # Vistoria de Imovel - Verificacao Consumo
    "112001": CLEVER,              # Devolucao de Valores - Ligacao
    "206004": CLEVER,              # Cancelamento Fatura - Chamados Service Now
    "206009": CLEVER,              # Retificacao de Fatura - Afericao HD
    COD_TRANSFERENCIA: CLEVER,     # Transferencia de Debitos para outra Ligacao
    "306006": ALEXANDRE,           # Retificacao de Fatura - Grandes Clientes
    "116001": ALEXANDRE,           # Repasse de Leitura - Grandes Clientes
    "106008": ZONAS_ERRO_LEITURA,  # Retificacao de Fatura - Erro de Leitura
    "106006": ZONAS_RETIFICACAO,   # Retificacao de Fatura (geral)
}

# Garantia de que toda OS dos tipos divididos por zona tem dono. Se a zona da
# OS nao esta nas listas acima (cidade nova, fora da planilha), vale a regional
# da cidade (ZONA_REGIONAL) e o responsavel por ela. Se nem a regional e
# conhecida, a OS vai para o RESPONSAVEL_SEM_REGIONAL.
DIVISAO_POR_REGIONAL = {
    "106008": {  # Erro de Leitura
        "LESTE": "MAYARA AMARAL DORNELLES", "OESTE": "MAYARA AMARAL DORNELLES",
        # FERIAS THAUANE - quando ela voltar, tire o '# ' das duas linhas dela e
        # apague as duas de baixo
        # "CENTRAL": "THAUANE REBELLO GARIN", "NORTE": "THAUANE REBELLO GARIN",
        # "SUL": "THAUANE REBELLO GARIN",
        "CENTRAL": "PEDRO ARTHUR ALVES DE FREITAS", "NORTE": "ELIANA CATARINA BALOK CHAGAS",
        "SUL": "HELLEN SCHIMIDT DIAS",
    },
    "106006": {  # Retificacao de Fatura (geral)
        "NORTE": "PEDRO ARTHUR ALVES DE FREITAS", "CENTRAL": "PEDRO ARTHUR ALVES DE FREITAS",
        "SUL": "HELLEN SCHIMIDT DIAS", "OESTE": "HELLEN SCHIMIDT DIAS",
        "LESTE": "ELIANA CATARINA BALOK CHAGAS",
    },
}
RESPONSAVEL_SEM_REGIONAL = "PEDRO ARTHUR ALVES DE FREITAS"

# Tipos que saem do HOP ao carregar a extracao: ninguem faz, nem aparecem
# na visao Todos. 306004 Comunicado Alto Consumo.
CODIGOS_FORA_DO_HOP = {"306004"}

# Colaboradores do HOP (filtro, ausencias) e as cidades de cada um (uniao das
# zonas dos tipos divididos por zona; quem so tem fila estadual fica com []).
COLABORADORES_ZONAS = {}
for _regra in DIVISAO_TIPOS.values():
    for _nome, _zonas in (_regra.items() if isinstance(_regra, dict) else [(_regra, [])]):
        COLABORADORES_ZONAS[_nome] = sorted(set(COLABORADORES_ZONAS.get(_nome, [])) | set(_zonas))
COLABORADORES_ZONAS = dict(sorted(COLABORADORES_ZONAS.items()))

# Login de encerramento (coluna "Usuario Encerramento") de cada colaborador da
# distribuicao. Na aba de Encerradas, usuarios fora desta lista (de outras
# equipes / divergentes) sao desconsiderados na contagem.
EQUIPE_LOGINS = {
    "ALEXANDRE PEDROSO LOPES": "ALEXANDRE.PLOPES",
    "AMANDA BARCELLOS": "AMANDA.BARCELLOS",
    "CLEVER FANFA SARMENTO JUNIOR": "CLEVER.JUNIOR",
    "ELIANA CATARINA BALOK CHAGAS": "ELIANA.CHAGAS",
    "FELIPE KENNE DE OLIVEIRA": "FELIPE.KENNE",
    "GABRIEL GODOI TEIXEIRA": "GABRIEL.GODOI",
    "HELLEN SCHIMIDT DIAS": "HELLEN.DIAS",
    "KEVIN SANSONOVICK MELLO": "KEVIN.COLOMBY",
    "MAYARA AMARAL DORNELLES": "MAYARA.DORNELLES",
    "PEDRO ARTHUR ALVES DE FREITAS": "PEDRO.FFREITAS",
    "THAUANE REBELLO GARIN": "THAUNE.GARIN",  # login como informado (Thaune.Garin)
}

# Tipos que so aparecem para o dono (DIVISAO_TIPOS): ficam fora da visao
# "Todos" (cards, graficos, tabela, mapa e lista de tipos da sidebar).
# 112001 Devolucao de Valores - Ligacao: so o Clever ve (desde 27/11/2026).
CODIGOS_SO_DO_DONO = {"112001"}

# NAO entram no rateio quando a ausencia de alguem e redistribuida para todos:
# Alexandre (fila de Grandes Clientes) e o Recruta (coringa, sem pessoa definida).
FORA_DA_REDISTRIBUICAO = {
    ALEXANDRE,
    RECRUTA,
}

# Opcao "BACKLOG" do filtro Tipo de Servico: agrupa os tipos que caem no
# backlog do Faturamento. A comparacao e pelo nome, ignorando acento,
# caixa, pontuacao e espacos. Para incluir/remover um tipo, edite a lista.
OPCAO_BACKLOG = "BACKLOG"
TIPOS_BACKLOG = [
    "Cancelamento Fatura - Cobrança Indevida",
    "Cancelamento Fatura - Chamados Service Now",
    "Retificação de Fatura",
    "Retificação de Fatura - Erro de Leitura",
    "Retificação de Fatura - Vazamento",
    "Retificação de Fatura - Disp Esgoto",
    "Retificação de Fatura - Aferição HD",
    "Retificação de Fatura - Grandes Clientes",
    "Transferência de Débitos para outra Ligação",
]

# Tipos que so aparecem no HOP depois de executados em campo: so entram as
# OS com "Ocorrência Encerramento" = EXECUTADO (ex.: "0-EXECUTADO"); vazias ou
# com outra ocorrencia (Cliente ausente, Suspenso...) ficam ocultas.
# Comparacao pelo nome, igual ao BACKLOG.
TIPOS_EXIGEM_OCORRENCIA = [
    "Repasse de Leitura - Grandes Clientes",
    "Verificação de Consumo - Faturamento",
    "Vistoria de Imóvel - Verificação Consumo",
]

# ---------------------------------------------------------------------------
# MAPEAMENTO ZONA -> CIDADE
# ---------------------------------------------------------------------------
ZONA_CIDADE = {
    1: "Agudo", 2: "Ajuricaba", 4: "Alecrim", 5: "Alegrete", 6: "Alpestre",
    7: "Alvorada", 8: "Antonio Prado", 9: "Arambare", 10: "Aratiba",
    11: "Arroio do Meio", 12: "Arroio dos Ratos", 13: "Arroio do Tigre",
    14: "Arroio Grande", 15: "Arvorezinha", 17: "Barao de Cotegipe",
    18: "Barracão", 19: "Barra do Ribeiro", 20: "Barros Cassal",
    21: "Bento Goncalves", 22: "Boa Vista do Burica", 23: "Bom Jesus",
    24: "Bom Retiro do Sul", 25: "Bossoroca", 26: "Braga", 27: "Butia",
    28: "Caçapava do Sul", 29: "Cacequi", 30: "Cachoeira do Sul",
    31: "Cachoeirinha", 32: "Cacique Doble", 33: "Caibaté", 34: "Camaqua",
    35: "Cambara do Sul", 36: "Campina das Missões", 37: "Campinas do Sul",
    38: "Campo Bom", 39: "Campo Novo", 40: "Nao-Me-Toque",
    41: "Candelária", 42: "Cândido Godoi", 43: "Canela", 44: "Canguçu",
    45: "Canoas", 46: "Capao da Canoa", 47: "Capela de Santana",
    48: "Carazinho", 49: "Carlos Barbosa", 50: "Casca", 51: "Catuipe",
    52: "Cerro Largo", 53: "Chapada", 54: "Charqueadas", 55: "Chiapetta",
    56: "Chui", 57: "Cidreira", 58: "Ciriaco", 59: "Colorado",
    60: "Condor", 61: "Constantina", 62: "Coronel Bicaco",
    63: "Crissiumal", 64: "Cristal", 65: "Cruz Alta",
    66: "Cruzeiro do Sul", 67: "David Canabarro", 68: "Dois Irmaos",
    69: "Dom Feliciano", 70: "Dom Pedrito", 71: "Dona Francisca",
    72: "Encantado", 73: "Encruzilhada do Sul", 74: "Erebango",
    75: "Erechim", 76: "Erval Grande", 77: "Erval Seco",
    78: "Esmeralda", 79: "Espumoso", 80: "Estacao",
    81: "Estancia Velha", 82: "Esteio", 83: "Estrela",
    84: "Farroupilha", 85: "Feliz", 86: "Flores da Cunha",
    87: "Fontoura Xavier", 88: "Formigueiro", 89: "Frederico Westphalen",
    90: "Garibaldi", 91: "Gaurama", 92: "General Camara",
    93: "Getulio Vargas", 94: "Giruá", 95: "Gramado", 96: "Gravatai",
    97: "Guaiba", 98: "Guapore", 99: "Guarani das Missões",
    100: "Herval", 101: "Horizontina", 102: "Humaitá", 103: "Ibiaca",
    104: "Ibiraiaras", 105: "Ibiruba", 106: "Igrejinha", 107: "Ijui",
    108: "Ilopolis", 109: "Irai", 110: "Itaqui",
    111: "Itatiba do Sul", 113: "Jacutinga", 114: "Jaguarao",
    115: "Jaguari", 116: "Julio de Castilhos", 117: "Lagoa Vermelha",
    118: "Lajeado", 119: "Lavras do Sul", 120: "Liberato Salzano",
    121: "Machadinho", 122: "Manoel Viana", 123: "Marau",
    124: "Marcelino Ramos", 125: "Mariano Moro", 127: "Mata",
    128: "Maximiliano de Almeida", 129: "Minas do Leao",
    130: "Miraguaí", 131: "Montenegro", 132: "Mostardas",
    133: "Nonoai", 135: "Nova Araca", 136: "Nova Bassano",
    137: "Nova Brescia", 138: "Nova Palma", 139: "Nova Petropolis",
    140: "Nova Prata", 141: "Nova Roma do Sul", 143: "Osorio",
    144: "Paim Filho", 145: "Palmares do Sul",
    146: "Palmeira das Missoes", 147: "Palmitinho", 148: "Panambi",
    149: "Pantano Grande", 150: "Parai", 151: "Passo Fundo",
    152: "Pedras Altas", 153: "Pedro Osorio", 154: "Pejucara",
    155: "Balneario Pinhal", 156: "Pinheiro Machado", 157: "Piratini",
    158: "Planalto", 159: "Porto Lucena", 160: "Porto Xavier",
    161: "Putinga", 162: "Quarai", 163: "Redentora",
    164: "Restinga Seca", 165: "Rio Grande", 166: "Rio Pardo",
    167: "Roca Sales", 168: "Rodeio Bonito", 169: "Rolante",
    170: "Ronda Alta", 171: "Rondinha", 173: "Rosario do Sul",
    174: "Salto do Jacui", 175: "Salvador do Sul", 176: "Sananduva",
    177: "Santa Barbara do Sul", 178: "Santa Cruz do Sul",
    179: "Santa Maria", 180: "Santana da Boa Vista",
    181: "Nova Santa Rita", 182: "Santa Rosa",
    184: "Santa Vitoria do Palmar", 185: "Santiago",
    186: "Santo Angelo", 187: "Santo Antonio da Patrulha",
    188: "Santo Antonio das Missões", 189: "Santo Augusto",
    190: "Santo Cristo", 191: "Sao Borja",
    192: "Sao Francisco de Assis", 193: "Sao Francisco de Paula",
    194: "São Gabriel", 195: "Sao Jeronimo",
    196: "Sao Jose do Norte", 197: "Sao Jose do Ouro",
    198: "Sao Lourenco do Sul", 199: "São Luiz Gonzaga",
    200: "Sao Marcos", 201: "São Martinho", 202: "São Nicolau",
    204: "Sao Pedro do Sul", 205: "Sao Sebastiao do Cai",
    206: "Sao Sepe", 207: "Sao Valentim",
    208: "Sao Vicente do Sul", 209: "Sapiranga",
    210: "Sapucaia do Sul", 211: "Sarandi", 212: "Seberi",
    213: "Selbach", 214: "Serafina Correa", 215: "Sertao",
    216: "Severiano de Almeida", 217: "Sobradinho", 218: "Soledade",
    219: "Tapejara", 220: "Tapera", 221: "Tapes", 222: "Taquara",
    223: "Taquari", 224: "Tenente Portela", 225: "Terra de Areia",
    226: "Torres", 227: "Tramandai", 228: "Tres Coroas",
    229: "Três de Maio", 230: "Três Passos", 231: "Tucunduva",
    232: "Tupancireta", 233: "Tuparendi", 235: "Vacaria",
    236: "Venancio Aires", 237: "Veranopolis", 238: "Viadutos",
    239: "Viamao", 240: "Vicente Dutra", 241: "Victor Graeff",
    242: "Independência", 245: "Xangri-La", 248: "Silveira Martins",
    249: "Portao", 250: "Faxinal do Soturno", 251: "Caicara",
    256: "Doutor Maurício Cardoso", 257: "Entre-Ijuís", 258: "Cerrito",
    261: "Campos Borges", 262: "Fagundes Varela",
    263: "Capivari do Sul", 269: "Dilermando de Aguiar",
    270: "Jaquirana", 272: "Imbe", 275: "Triunfo", 276: "Paverama",
    277: "Aceguá", 279: "Maçambará", 280: "Entre Rios do Sul",
    281: "Capão do Leão", 283: "Amaral Ferrador", 284: "Itaara",
    285: "Parobe", 286: "Fortaleza dos Valos", 289: "Vila Flores",
    292: "Morro Reuter", 293: "Sede Nova", 294: "Eldorado do Sul",
    295: "Trindade do Sul", 296: "Nova Esperanca do Sul",
    297: "Cotipora", 298: "Glorinha", 299: "Faxinalzinho",
    311: "Nova Hartz", 403: "Riozinho", 404: "Cerro Grande do Sul",
    405: "Água Santa", 406: "Ivora", 408: "Vista Alegre",
    409: "Vista Gaucha", 410: "Lagoao",
    411: "São Miguel das Missões", 412: "Ipe", 413: "Barao",
    414: "Arroio do Sal", 415: "Tres Cachoeiras",
    416: "Santa Maria do Herval", 418: "Sao Joao da Urtiga",
    419: "Sao Jorge", 420: "Aurea", 421: "Caseiros",
    422: "Boqueirao do Leao", 423: "Morro Redondo",
    425: "Sao Jose do Herval", 426: "Barra Do Guarita",
    429: "Taquarucu do Sul", 430: "Tavares", 432: "Alto Alegre",
    433: "Barra do Quarai", 435: "Jaboticaba", 438: "Unistalda",
    439: "Sentinela do Sul", 441: "Tiradentes do Sul",
    442: "Inhacorá", 443: "Derrubadas", 444: "Barao do Triunfo",
    445: "Sao Pedro da Serra", 446: "Sertao Santana",
    447: "Santo Expedito do Sul", 449: "Campestre da Serra",
    451: "Pinto Bandeira", 452: "São José do Inhacorá",
    455: "Ametista do Sul", 458: "Sao Jose dos Ausentes",
    460: "Pinheirinho do Vale", 461: "Bom Progresso",
    463: "Mariana Pimentel", 465: "Marques de Souza",
    466: "Chuvisca", 467: "Vila Nova do Sul", 468: "Passa Sete",
    490: "Lagoa Bonita do Sul", 491: "Rio dos Indios",
    497: "Santa Margarida do Sul", 498: "Itapuca",
    499: "Muitos Capoes",
}

# ---------------------------------------------------------------------------
# Credenciais ADM
# ---------------------------------------------------------------------------
ADMIN_USER = "admin"
ADMIN_PASS = "fat2026"

# ---------------------------------------------------------------------------
# Funcoes auxiliares
# ---------------------------------------------------------------------------

def load_audit_log():
    if os.path.exists(AUDIT_FILE):
        with open(AUDIT_FILE, "r") as f:
            return json.load(f)
    return []


def save_audit_log(log):
    with open(AUDIT_FILE, "w") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)


def add_audit_entry(colaborador, action="download"):
    log = load_audit_log()
    log.append({
        "timestamp": datetime.now(BR_TZ).strftime("%d/%m/%Y %H:%M:%S"),
        "colaborador": colaborador,
        "action": action,
    })
    save_audit_log(log)


def load_absence_config():
    if os.path.exists(ABSENCE_FILE):
        with open(ABSENCE_FILE, "r") as f:
            return json.load(f)
    return {}


def save_absence_config(config):
    with open(ABSENCE_FILE, "w") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)


def load_redistribuicao():
    """{nº da OS: {"dono": colaborador, "ausente": de quem saiu}}."""
    if os.path.exists(REDIST_FILE):
        with open(REDIST_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_redistribuicao(fixos):
    with open(REDIST_FILE, "w", encoding="utf-8") as f:
        json.dump(fixos, f, ensure_ascii=False, indent=2)


@st.cache_resource
def _trava_redistribuicao():
    """Uma trava so para o app todo: duas pessoas abrindo o HOP ao mesmo
    tempo nao podem sortear donos diferentes para a mesma OS."""
    return threading.Lock()


def _chave_os(valor):
    """Nº da OS como texto estavel (123 e 123.0 viram '123')."""
    try:
        f = float(valor)
        if f.is_integer():
            return str(int(f))
    except (TypeError, ValueError):
        pass
    return str(valor).strip()


# ---------------------------------------------------------------------------
# Tempos de analise (botoes "Abrir SCAE" e "Feito" da fila do colaborador)
# Gravado como a Auditoria: arquivo JSON no disco do Streamlit, que e apagado
# quando o app reinicia (commit, app dormindo). Baixar o Excel no fim do dia
# (painel admin > Tempos de Analise) para guardar o historico.
# ---------------------------------------------------------------------------
TEMPOS_FILE = "tempos_os.json"
ATRASO_INICIO_SEG = 5  # o tempo so comeca 5 s depois de clicar em Abrir SCAE
MARGEM_RETORNO_MIN = 30  # OS Feita que segue aberta num relatorio carregado 30+ min depois = voltou
TEMPO_SUSPEITO_SEG = 10  # Feito com menos que isso = tempo suspeito (fora das medias)
TEMPO_MAXIMO_SEG = 40 * 60  # Feito com mais de 40 min = fora das medias (OS esquecida aberta)
SCAE_CONSULTA = "https://scae.aegea.com.br/ords/corsan/r/aegea/gss101/consulta-cliente"
SCAE_ITEM_LIGACAO = "P36_NUM_LIGACAO_PF"  # campo "ligacao" da tela Consulta Cliente


def link_scae(ligacao):
    """Consulta Cliente do SCAE ja com a ligacao preenchida (sem 'session':
    cada um entra com o proprio login)."""
    lig = _chave_os(ligacao)
    if not lig or lig.lower() == "nan":
        return f"{SCAE_CONSULTA}?clear=36"
    return f"{SCAE_CONSULTA}?clear=36&{SCAE_ITEM_LIGACAO.lower()}={lig}"


@st.cache_resource
def _trava_tempos():
    """Trava do arquivo de tempos (varias pessoas clicando ao mesmo tempo)."""
    return threading.Lock()


def load_tempos():
    """[{colaborador, solicitacao, ligacao, tipo, cidade, data_tramite,
    inicio, fim, duracao_seg}] - fim/duracao vazios = analise em andamento."""
    if os.path.exists(TEMPOS_FILE):
        try:
            with open(TEMPOS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return []
    return []


def save_tempos(registros):
    with open(TEMPOS_FILE, "w", encoding="utf-8") as f:
        json.dump(registros, f, ensure_ascii=False, indent=2)


def status_registro(r):
    """Status de um registro de tempo: andamento, aguardando, feito ou outro.
    (Registros antigos, sem 'status': com fim = feito; sem fim = andamento.)"""
    status = r.get("status")
    if isinstance(status, str) and status:
        return status
    fim = r.get("fim")
    return "feito" if isinstance(fim, str) and fim else "andamento"


def _agora_txt():
    return datetime.now(BR_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _segundos_desde(inicio_txt):
    inicio = datetime.strptime(inicio_txt, "%Y-%m-%d %H:%M:%S").replace(tzinfo=BR_TZ)
    return max(0, int((datetime.now(BR_TZ) - inicio).total_seconds()))


def _registro_os(registros, colab, solicitacao):
    """Registro mais recente daquela OS do colaborador (ou None)."""
    return next((r for r in reversed(registros)
                 if r.get("colaborador") == colab and r.get("solicitacao") == solicitacao), None)


def relatorio_carregado_em():
    """Quando o relatorio atual foi carregado no HOP (None se nao se sabe)."""
    txt = st.session_state.get("relatorio_carregado_em")
    try:
        return datetime.strptime(txt, "%Y-%m-%d %H:%M:%S") if txt else None
    except (TypeError, ValueError):
        return None


def os_retornou(r, carregado_em):
    """OS fechada no HOP (Feito ou Encerrado por outro) que continua em aberto
    num relatorio carregado bem depois (MARGEM_RETORNO_MIN): ela voltou e precisa
    de nova analise. Relatorio carregado logo depois do Feito pode ter sido
    exportado antes do encerramento no SCAE, por isso a margem."""
    if not r or not carregado_em or status_registro(r) not in ("feito", "outro"):
        return False
    fim = r.get("fim")
    if not isinstance(fim, str) or not fim:
        return False
    try:
        fim_dt = datetime.strptime(fim, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return carregado_em - fim_dt >= timedelta(minutes=MARGEM_RETORNO_MIN)


def iniciar_analise(colab, os_info):
    """Botao 'Abrir SCAE': marca o inicio da analise da OS (uma por vez)."""
    with _trava_tempos():
        registros = load_tempos()
        if any(r.get("colaborador") == colab and status_registro(r) == "andamento" for r in registros):
            return  # ja tem uma em andamento: resolve ela antes
        anterior = _registro_os(registros, colab, os_info["solicitacao"])
        if anterior and status_registro(anterior) in ("andamento", "aguardando"):
            return  # OS ja aberta (aguardando retorno): nao conta tempo de novo
        registros.append({
            **os_info,
            "colaborador": colab,
            # +5 s: tempo de chegar na tela de analise do SCAE depois de abrir
            "inicio": (datetime.now(BR_TZ) + timedelta(seconds=ATRASO_INICIO_SEG)).strftime("%Y-%m-%d %H:%M:%S"),
            "fim": None,
            "duracao_seg": None,
            "status": "andamento",
        })
        save_tempos(registros)


def concluir_analise(colab, solicitacao, os_info=None):
    """Botao 'Feito'. Em andamento: grava o tempo gasto. Aguardando retorno:
    so fecha a OS (vale o tempo da primeira analise, ate o 'Aguardando').
    Devolucao que ja veio com #00 (sem analise cronometrada): fecha sem tempo."""
    with _trava_tempos():
        registros = load_tempos()
        r = _registro_os(registros, colab, solicitacao)
        if r is None and os_info:
            registros.append({**os_info, "colaborador": colab, "inicio": None,
                              "fim": _agora_txt(), "duracao_seg": None, "status": "feito"})
            save_tempos(registros)
            return
        if r is None:
            return
        st_atual = status_registro(r)
        if st_atual == "andamento":
            r["duracao_seg"] = _segundos_desde(r["inicio"])
        if st_atual in ("andamento", "aguardando"):
            r["fim"] = _agora_txt()
            r["status"] = "feito"
            save_tempos(registros)


def aguardar_retorno(colab, solicitacao):
    """Botao 'Aguardando retorno': para o tempo (fica valendo o da primeira
    analise), a OS continua aberta com os botoes e a fila anda."""
    with _trava_tempos():
        registros = load_tempos()
        r = _registro_os(registros, colab, solicitacao)
        if r is None or status_registro(r) != "andamento":
            return
        r["duracao_seg"] = _segundos_desde(r["inicio"])
        r["aguardando_desde"] = _agora_txt()
        r["status"] = "aguardando"
        save_tempos(registros)


def encerrado_por_outro(colab, os_info):
    """Botao 'Encerrado por outro colaborador': fecha a OS sem contar tempo
    e a fila anda (como o Feito)."""
    with _trava_tempos():
        registros = load_tempos()
        r = _registro_os(registros, colab, os_info["solicitacao"])
        if r is None:
            r = {**os_info, "colaborador": colab, "inicio": None}
            registros.append(r)
        if status_registro(r) in ("feito", "outro"):
            return
        r["fim"] = _agora_txt()
        r["duracao_seg"] = None  # sem tempo de analise
        r["status"] = "outro"
        save_tempos(registros)


FILA_ALTURA = 720  # ~20 linhas visiveis; o resto com a barra de rolagem
# Quem tem muitas OS aguardando retorno (Devolucao com #00): o Detalhamento
# ganha duas abas, "Fila" e "Aguardando retorno" (paginada, sem animacao)
COLABS_ABA_AGUARDANDO = {"CLEVER FANFA SARMENTO JUNIOR"}
ESP_POR_PAGINA = 20


def _id_html(valor):
    """Texto seguro para usar dentro de nome de chave/classe CSS."""
    return re.sub(r"[^A-Za-z0-9]", "", _chave_os(valor))


def solicitacoes_feitas(colab):
    """Nº das solicitacoes ja encerradas pelo colaborador no HOP (Feito ou
    Encerrado por outro). Aguardando retorno e OS que voltou continuam em aberto."""
    carregado = relatorio_carregado_em()
    ultimos = {}
    for r in load_tempos():  # o registro mais recente de cada OS
        if r.get("colaborador") == colab:
            ultimos[r.get("solicitacao")] = r
    return {sol for sol, r in ultimos.items()
            if status_registro(r) in ("feito", "outro") and not os_retornou(r, carregado)}


def solicitacoes_executadas_hop():
    """Nº das OS encerradas no HOP (Feito ou Encerrado por outro, de qualquer
    colaborador) que saem do grafico do Tramite e dos cards do topo.
    A OS volta assim que um relatorio carregado DEPOIS do Feito ainda a traz em
    aberto (nao foi encerrada no sistema). Se ela ja saiu do relatorio, nada muda."""
    carregado = relatorio_carregado_em()
    ultimos = {}
    for r in load_tempos():  # o registro mais recente de cada OS
        ultimos[_chave_os(r.get("solicitacao"))] = r
    executadas = set()
    for sol, r in ultimos.items():
        if status_registro(r) not in ("feito", "outro"):
            continue
        try:
            fim_dt = datetime.strptime(r.get("fim"), "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            continue
        if carregado is not None and carregado > fim_dt:
            continue  # relatorio novo e a OS segue em aberto: volta a contar
        executadas.add(sol)
    return executadas


def _periodo_vg_css():
    """Filtro por dia da Pendentes no canto direito da barra Pendentes/Encerradas."""
    st.markdown(
        """
        <style>
        /* So o bloco de sub-abas (Pendentes/Encerradas), nao o de fora */
        [data-testid="stTabs"]:has(.st-key-vg_periodo_box):not(:has([data-testid="stTabs"] .st-key-vg_periodo_box)) {
            position: relative;
        }
        /* A animacao de entrada da aba (transform) prende o absolute no painel
           da Pendentes; sem ela o filtro sobe para a linha das sub-abas */
        [data-testid="stTabPanel"]:has(.st-key-vg_periodo_box):not(:has([data-testid="stTabPanel"] .st-key-vg_periodo_box)) {
            animation: none !important;
            transform: none !important;
            filter: none !important;
        }
        .st-key-vg_periodo_box {
            position: absolute !important;
            top: 0;
            right: 0;
            width: 340px !important;
            z-index: 5;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _fila_css():
    st.markdown(
        """
        <style>
        [class*="st-key-iniciar_"] { display: none !important; }
        /* ---------------- Moldura e grade ---------------- */
        .st-key-hub_fila, .st-key-hub_fila2 {
            border: 1px solid rgba(22, 32, 63, 0.12);
            border-radius: 16px;
            overflow: hidden;
            gap: 0 !important;
            background: rgba(22, 32, 63, 0.02);
        }
        /* Corpo rolavel: cresce ate ~20 linhas e depois rola (sem sobrar espaco) */
        [data-testid="stLayoutWrapper"]:has(> .st-key-hub_fila_corpo),
        [data-testid="stLayoutWrapper"]:has(> .st-key-hub_fila2_corpo) {
            height: auto !important;
            max-height: 820px;
        }
        .st-key-hub_fila_corpo, .st-key-hub_fila2_corpo {
            height: auto !important;
            max-height: 820px;
            flex: 0 1 auto !important;
            overflow-y: auto;
            gap: 0 !important;
        }
        /* Mesma grade para cabecalho, linhas e linhas com botoes: colunas alinhadas */
        .hub-fila-grid,
        [class*="st-key-hubrow_"] {
            display: grid !important;
            grid-template-columns: 0.45fr 1.1fr 1.1fr 2.6fr 1.1fr 1.3fr 1.7fr;
            column-gap: 1rem;
            row-gap: 0 !important;
            align-items: center;
            padding: 0 18px;
            min-height: 44px;
            font-size: 15px;
            color: rgba(22, 32, 63, 0.88);
            border-bottom: 1px solid rgba(22, 32, 63, 0.06);
        }
        .hub-fila-grid > div { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        /* Alinhamento como no Excel: Nº Solicitacao a esquerda, o resto no centro */
        .hub-fila-grid > div:nth-child(n+3) { text-align: center; }
        /* Coluna # (numero da linha) */
        .hub-fila-grid > div:first-child, .hub-fila-num {
            color: rgba(22, 32, 63, 0.42);
            font-size: 13px;
            font-weight: 600;
            font-variant-numeric: tabular-nums;
        }
        .hub-fila-centro { text-align: center; }
        .hub-fila-linha { transition: background 0.12s ease; }
        .hub-fila-linha:hover { background: rgba(22, 32, 63, 0.035); }
        /* O Streamlit puxa cada texto 16px para cima (margem negativa): aqui
           isso fazia a linha da vez subir por cima do cabecalho */
        .st-key-hub_fila [data-testid="stMarkdownContainer"],
        .st-key-hub_fila2 [data-testid="stMarkdownContainer"] { margin-bottom: 0 !important; }
        .st-key-hub_fila [data-testid="stElementContainer"],
        .st-key-hub_fila2 [data-testid="stElementContainer"] { margin: 0 !important; }
        /* Cabecalho fixo no topo da area rolavel */
        .st-key-hub_fila_corpo > [data-testid="stElementContainer"]:first-child,
        .st-key-hub_fila2_corpo > [data-testid="stElementContainer"]:first-child {
            position: sticky;
            top: 0;
            z-index: 3;
            background: #F3F7FE;
            backdrop-filter: blur(8px);
            -webkit-backdrop-filter: blur(8px);
        }
        .hub-fila-cab {
            min-height: 44px;
            background: rgba(22, 32, 63, 0.05);
            border-bottom: 1px solid rgba(22, 32, 63, 0.12);
            font-size: 12px;
            font-weight: 700;
            letter-spacing: 0.06em;
            text-transform: uppercase;
            color: rgba(22, 32, 63, 0.55);
        }
        .hub-fila-feita { color: rgba(22, 32, 63, 0.34); }
        .hub-fila-atrasada { color: #E8615F; font-weight: 700; }
        .hub-fila-feita .hub-fila-atrasada { color: rgba(232, 97, 95, 0.4); }

        /* ---------------- Selos de status (linhas encerradas) ---------------- */
        .hub-selo {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 4px 12px;
            border-radius: 999px;
            font-size: 12.5px;
            font-weight: 700;
            letter-spacing: 0.01em;
            line-height: 1.4;
        }
        .hub-selo--feito { background: rgba(53, 185, 166, 0.13); color: #1E9C8F; }
        .hub-selo--outro { background: rgba(232, 97, 95, 0.12); color: #D94A48; }
        .hub-selo__sep { opacity: 0.5; font-weight: 500; }
        .hub-selo--volta { background: rgba(243, 146, 50, 0.14); color: #C47414; }
        .hub-retornou {
            display: inline-block;
            margin-right: 8px;
            color: #C47414;
            font-weight: 800;
        }

        /* ---------------- Linhas com botoes ---------------- */
        [class*="st-key-hubrow_"] {
            min-height: 62px;
            padding: 9px 18px 9px 15px;
            margin: 0 !important;
        }
        /* OS da vez (proxima da fila / em analise): bem destacada */
        [class*="st-key-hubrow_vez_"] {
            min-height: 70px;
            background: linear-gradient(90deg, rgba(53, 185, 166, 0.22), rgba(53, 185, 166, 0.07)) !important;
            border-left: 5px solid #35B9A6;
            box-shadow: inset 0 0 0 1px rgba(53, 185, 166, 0.55), 0 0 18px rgba(53, 185, 166, 0.12);
            padding-left: 13px !important;
        }
        [class*="st-key-hubrow_vez_"] .hub-fila-cel { color: #16203F; font-size: 16px; }
        [class*="st-key-hubrow_vez_"] .hub-fila-num { color: #1E9C8F; font-weight: 800; }
        /* OS aguardando retorno: discreta, sem disputar atencao com a da vez */
        [class*="st-key-hubrow_esp_"] {
            background: rgba(22, 32, 63, 0.025) !important;
            border-left: 3px dashed rgba(22, 32, 63, 0.45);
        }
        [class*="st-key-hubrow_esp_"] .hub-fila-cel { color: rgba(22, 32, 63, 0.72); font-weight: 600; }
        /* Rotulo da situacao, embaixo do tipo */
        .hub-fila-tipo { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .hub-sub {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            margin-top: 4px;
            padding: 2px 10px;
            border-radius: 999px;
            font-size: 11px;
            font-weight: 800;
            letter-spacing: 0.05em;
            text-transform: uppercase;
        }
        .hub-sub--vez { background: rgba(53, 185, 166, 0.18); color: #1E9C8F; }
        .hub-sub--run { background: #35B9A6; color: #16203F; }
        .hub-sub--esp { background: rgba(22, 32, 63, 0.10); color: rgba(22, 32, 63, 0.8); }
        .hub-sub__ponto {
            width: 7px; height: 7px; border-radius: 50%; background: #16203F;
            animation: hubRespira 1.4s ease-in-out infinite;
        }
        [class*="st-key-hubrow_"] > [data-testid="stElementContainer"],
        [class*="st-key-hubrow_"] > [data-testid="stLayoutWrapper"] {
            width: auto !important;
            min-width: 0;
            margin: 0 !important;
        }
        [class*="st-key-hubrow_"] [data-testid="stLayoutWrapper"] > div { gap: 0 !important; }
        .hub-fila-cel {
            font-size: 15px;
            font-weight: 700;
            color: #16203F;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }
        [class*="st-key-hubrow_"] [data-testid="stMarkdownContainer"] p { margin: 0; }
        /* Nada de "levantar" ao clicar/passar o mouse */
        [class*="st-key-hubrow_"] a, [class*="st-key-hubrow_"] button,
        [class*="st-key-hubrow_"] a:hover, [class*="st-key-hubrow_"] a:active, [class*="st-key-hubrow_"] a:focus,
        [class*="st-key-hubrow_"] button:hover, [class*="st-key-hubrow_"] button:active,
        [class*="st-key-hubrow_"] button:focus {
            transform: none !important;
            top: 0 !important;
        }

        /* Abrir SCAE: pilula verde-agua com icone de "abrir em nova aba" */
        [class*="st-key-hubrow_"] [data-testid="stLinkButton"] a {
            min-height: 40px !important;
            border-radius: 999px !important;
            background: rgba(53, 185, 166, 0.12) !important;
            border: 1px solid rgba(53, 185, 166, 0.55) !important;
            color: #1E9C8F !important;
            box-shadow: none !important;
            transition: background 0.15s ease, border-color 0.15s ease !important;
        }
        [class*="st-key-hubrow_"] [data-testid="stLinkButton"] a:hover {
            background: rgba(53, 185, 166, 0.24) !important;
            border-color: #35B9A6 !important;
        }
        [class*="st-key-hubrow_"] [data-testid="stLinkButton"] a p {
            color: inherit !important;
            font-size: 14px !important;
            font-weight: 700 !important;
        }
        [class*="st-key-hubrow_"] [data-testid="stLinkButton"] [data-testid="stIconMaterial"] {
            font-size: 18px !important;
        }

        /* Grupo de acoes: uma barra unica com os 3 icones (segmentado) */
        [class*="st-key-acoes_"] {
            display: flex !important;
            flex-direction: row !important;
            gap: 4px !important;
            align-items: center;
            padding: 4px;
            border-radius: 14px;
            background: rgba(22, 32, 63, 0.04);
            border: 1px solid rgba(22, 32, 63, 0.10);
        }
        [class*="st-key-acoes_"] > [data-testid="stElementContainer"] {
            width: auto !important;
            flex: 1 1 0;
            min-width: 0;
        }
        [class*="st-key-acoes_"] button {
            min-height: 36px !important;
            height: 36px;
            padding: 0 !important;
            border-radius: 10px !important;
            border: none !important;
            background: transparent !important;
            box-shadow: none !important;
            transition: background 0.15s ease, color 0.15s ease !important;
        }
        /* Icone no meio do botao (o rotulo e vazio: so o icone aparece) */
        [class*="st-key-acoes_"] button > div {
            justify-content: center !important;
            width: 100%;
            gap: 0 !important;
        }
        [class*="st-key-acoes_"] button > div > span {
            justify-content: center !important;
            width: 100%;
            gap: 0 !important;  /* o espaco reservado ao rotulo (vazio) tirava o icone do centro */
        }
        [class*="st-key-acoes_"] button p { display: none !important; }
        [class*="st-key-acoes_"] button [data-testid="stIconMaterial"] {
            margin: 0 !important;
            font-size: 21px !important;
        }
        /* Feito: acao principal, verde-agua cheio */
        [class*="st-key-feito_"] button:not(:disabled) {
            background: #35B9A6 !important;
            color: #16203F !important;
        }
        [class*="st-key-feito_"] button:not(:disabled):hover { background: #1E9C8F !important; }
        /* Aguardando retorno: icone branco; ativo (OS aguardando) = branco cheio */
        [class*="st-key-aguardar_"] button:not(:disabled) { color: #26317F !important; }
        [class*="st-key-aguardar_"] button:not(:disabled):hover { background: rgba(22, 32, 63, 0.14) !important; }
        /* OS aguardando: o botao continua transparente; o icone "respira"
           devagar e um ponto branco pulsando aparece antes do Nº Solicitacao */
        [class*="st-key-aguardando_"] button,
        [class*="st-key-aguardando_"] button:disabled {
            background: transparent !important;
            color: #16203F !important;
            opacity: 1 !important;
            cursor: default !important;
        }
        [class*="st-key-aguardando_"] button [data-testid="stIconMaterial"] {
            animation: hubRespira 2.2s ease-in-out infinite;
        }
        @keyframes hubRespira { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
        /* Aba Aguardando retorno (muitas linhas): nada animado, pagina leve */
        .st-key-hub_fila2 [data-testid="stIconMaterial"] { animation: none !important; }
        .hub-ponto-esp {
            display: inline-block;
            width: 8px;
            height: 8px;
            margin-right: 9px;
            border-radius: 50%;
            background: #26317F;
            vertical-align: middle;
            animation: hubPonto 2.2s ease-out infinite;
        }
        @keyframes hubPonto {
            0% { box-shadow: 0 0 0 0 rgba(22, 32, 63, 0.55); }
            70% { box-shadow: 0 0 0 7px rgba(22, 32, 63, 0); }
            100% { box-shadow: 0 0 0 0 rgba(22, 32, 63, 0); }
        }
        /* Encerrado por outro colaborador: icone vermelho */
        [class*="st-key-outro_"] button:not(:disabled) { color: #E8615F !important; }
        [class*="st-key-outro_"] button:not(:disabled):hover { background: rgba(232, 97, 95, 0.16) !important; }
        /* Bloqueados (antes do Abrir SCAE): so o icone bem apagado */
        [class*="st-key-feito_"] button:disabled,
        [class*="st-key-aguardar_"] button:disabled,
        [class*="st-key-outro_"] button:disabled {
            background: transparent !important;
            color: rgba(22, 32, 63, 0.22) !important;
            cursor: not-allowed !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def _fila_linha_html(l, regs_os, voltou=False):
    """Uma linha sem botoes (feita, encerrada por outro ou ainda na fila).
    voltou: OS que tinha sido fechada no HOP mas continua em aberto (de volta a fila)."""
    r = regs_os.get(l["solicitacao"])
    st_os = None if voltou else (status_registro(r) if r else None)
    fechada = st_os in ("feito", "outro")
    classe = "hub-fila-grid hub-fila-feita" if fechada else "hub-fila-grid hub-fila-linha"
    data = (f'<span class="hub-fila-atrasada">{_esc(l["data"])}</span>'
            if l["atrasada"] else _esc(l["data"]))
    if st_os == "feito":
        status = ('<span class="hub-selo hub-selo--feito">✓ Feito'
                  f'<span class="hub-selo__sep">·</span>{fmt_duracao(r.get("duracao_seg"))}</span>')
    elif st_os == "outro":
        status = '<span class="hub-selo hub-selo--outro">Encerrado por outro</span>'
    elif voltou:
        status = ('<span class="hub-selo hub-selo--volta" title="Estava como Feito/Encerrado por outro, '
                  'mas continua em aberto no relatório">↺ Retornou</span>')
    else:
        status = ""
    return (f'<div class="{classe}"><div>{l["n"]}</div><div>{_esc(l["solicitacao"])}</div><div>{_esc(l["ligacao"])}</div>'
            f'<div title="{_esc(l["tipo"])}">{_esc(l["tipo"])}</div><div>{data}</div><div></div>'
            f'<div>{status}</div></div>')


def _fila_linha_botoes(l, colab, modo, voltou=False, sem_animacao=False):
    """Linha com botoes. modo: 'vez' (proxima da fila, ainda nao aberta),
    'andamento' (aberta, tempo contando) ou 'aguardando' (tempo parado)."""
    sol, sol_id, lig_id = l["solicitacao"], _id_html(l["solicitacao"]), _id_html(l["ligacao"])
    info = {k: l[k] for k in ("solicitacao", "ligacao", "tipo", "cidade", "data_tramite")}
    data = (f'<span class="hub-fila-atrasada">{_esc(l["data"])}</span>'
            if l["atrasada"] else _esc(l["data"]))
    chave_linha = f"hubrow_esp_{sol_id}" if modo == "aguardando" else f"hubrow_vez_{sol_id}"
    # Cada elemento abaixo vira uma celula da mesma grade das outras linhas
    with st.container(key=chave_linha):
        ponto = ('<span class="hub-ponto-esp" title="Aguardando retorno"></span>'
                 if modo == "aguardando" and not sem_animacao else "")
        if voltou:
            ponto += ('<span class="hub-retornou" title="Retornou: estava como Feito/Encerrado por outro, '
                      'mas continua em aberto no relatório">↺</span>')
        st.markdown(f'<div class="hub-fila-num">{l["n"]}</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="hub-fila-cel">{ponto}{_esc(sol)}</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="hub-fila-cel hub-fila-centro">{_esc(l["ligacao"])}</div>',
                    unsafe_allow_html=True)
        st.markdown(f'<div class="hub-fila-cel hub-fila-centro" title="{_esc(l["tipo"])}">'
                    f'<div class="hub-fila-tipo">{_esc(l["tipo"])}</div></div>',
                    unsafe_allow_html=True)
        st.markdown(f'<div class="hub-fila-cel hub-fila-centro">{data}</div>', unsafe_allow_html=True)

        # Coluna SCAE
        if modo == "vez":
            with st.container(key=f"scaeaba_{sol_id}_{lig_id}"):
                st.link_button("Abrir SCAE", link_scae(l["ligacao"]), icon=":material/open_in_new:", use_container_width=True)
                if JS_OK:
                    # Apertado pelo JS quando o link e clicado (marca o inicio)
                    st.button("Iniciar", key=f"iniciar_{sol_id}",
                              on_click=iniciar_analise, args=(colab, info))
                else:
                    st.button("Iniciar tempo", key=f"iniciarvis_{sol_id}",
                              on_click=iniciar_analise, args=(colab, info),
                              use_container_width=True)
        else:
            # Ja aberta: reabrir o SCAE nao reinicia o tempo
            st.link_button("Abrir SCAE", link_scae(l["ligacao"]), icon=":material/open_in_new:", use_container_width=True)

        # Coluna Status: Feito / Aguardando retorno / Encerrado por outro
        with st.container(key=f"acoes_{sol_id}"):
            st.button(" ", icon=":material/check:", key=f"feito_{sol_id}",
                      disabled=(modo == "vez"), use_container_width=True,
                      help="Feito" if modo != "vez" else "Feito (clique em Abrir SCAE primeiro)",
                      on_click=concluir_analise, args=(colab, sol, info))
            if modo == "aguardando":
                st.button(" ", icon=":material/hourglass_empty:", key=f"aguardando_{sol_id}",
                          disabled=True, use_container_width=True,
                          help="Aguardando retorno (tempo parado)")
            else:
                st.button(" ", icon=":material/hourglass_empty:", key=f"aguardar_{sol_id}",
                          disabled=(modo == "vez"), use_container_width=True,
                          help="Aguardando retorno" if modo != "vez"
                          else "Aguardando retorno (clique em Abrir SCAE primeiro)",
                          on_click=aguardar_retorno, args=(colab, sol))
            # So da para saber que outro encerrou depois de abrir a OS no SCAE
            st.button(" ", icon=":material/how_to_reg:", key=f"outro_{sol_id}",
                      disabled=(modo == "vez"), use_container_width=True,
                      help="Encerrado por outro colaborador" if modo != "vez"
                      else "Encerrado por outro colaborador (clique em Abrir SCAE primeiro)",
                      on_click=encerrado_por_outro, args=(colab, info))


def fila_de_analise(df_fila, colab):
    """Detalhamento do colaborador: Nº Solicitacao, Nº Ligacao, Tipo e Data
    Tramite (vermelha quando atrasada, como no grafico). Na proxima OS da fila
    (Data Tramite mais antiga): Abrir SCAE (inicia o tempo), Feito (encerra e
    grava o tempo), Aguardando retorno (para o tempo, a OS fica aberta com os
    botoes e a fila anda) e Encerrado por outro colaborador (fecha sem tempo).
    Moldura com ~20 linhas e barra de rolagem."""
    regs = [r for r in load_tempos() if r.get("colaborador") == colab]
    regs_os = {}
    for r in regs:  # o mais recente de cada OS
        regs_os[r.get("solicitacao")] = r
    andamento = next((r for r in reversed(regs) if status_registro(r) == "andamento"), None)
    carregado = relatorio_carregado_em()
    voltaram = {sol for sol, r in regs_os.items() if os_retornou(r, carregado)}

    df_ord = df_fila.sort_values("Data Tramite", ascending=True)
    cidades = cidades_das_os(df_ord)
    idades = dias_em_aberto(df_ord["Data Tramite"])
    dev = eh_devolucao(df_ord)
    linhas = []
    for idx, row in df_ord.iterrows():
        dt = row.get("Data Tramite")
        limite = PRAZO_DEVOLUCAO if bool(dev.get(idx, False)) else ATRASO_LIMITE
        idade = idades.get(idx)
        linhas.append({
            "n": len(linhas) + 1,
            # Devolucao de Valores com #00 no Parecer Tecnico ja entra como
            # Aguardando retorno, sem precisar clicar
            "dev00": bool(dev.get(idx, False)) and str(row.get("Status", "")) == STATUS_AGUARDANDO_RETORNO,
            "solicitacao": _chave_os(row.get("Nº da Solicitação")),
            "ligacao": _chave_os(row.get("Nº Ligação")),
            "tipo": str(row.get("Tipo de Solicitação") or ""),
            "data_tramite": dt.strftime("%d/%m/%Y %H:%M") if pd.notna(dt) else "",
            "data": dt.strftime("%d/%m/%Y") if pd.notna(dt) else "",
            "atrasada": bool(pd.notna(idade) and idade > limite),
            "cidade": cidades.get(idx, ""),
        })

    # A da vez: a em andamento, ou a mais antiga que ainda nao foi mexida
    if andamento:
        vez = andamento["solicitacao"]
    else:
        vez = next((l["solicitacao"] for l in linhas
                    if (l["solicitacao"] not in regs_os or l["solicitacao"] in voltaram)
                    and not l["dev00"]), None)

    _fila_css()

    # Analise aberta de uma OS que nao esta na lista (encerrada no SCAE e saiu do
    # relatorio novo, mudou de responsavel ou esta fora de um filtro): aviso com
    # os botoes para encerrar, senao a fila ficava travada
    if andamento and not any(l["solicitacao"] == vez for l in linhas):
        sol_orf = andamento["solicitacao"]
        info_orf = {k: andamento.get(k, "") for k in ("solicitacao", "ligacao", "tipo", "cidade", "data_tramite")}
        with st.container(key="hub_fila_orfa"):
            c_txt, c_feito, c_outro = st.columns([5, 1.2, 1.8], vertical_alignment="center")
            c_txt.warning(
                f"Análise em andamento: solicitação {sol_orf} (ligação {andamento.get('ligacao', '')}). "
                "Ela não aparece mais na sua lista (pode ter sido encerrada no SCAE ou mudado de "
                "responsável). Encerre aqui para liberar a próxima OS."
            )
            c_feito.button("✓ Feito", key=f"feito_orf_{_id_html(sol_orf)}", use_container_width=True,
                           help="Feito (conta o tempo da análise)",
                           on_click=concluir_analise, args=(colab, sol_orf))
            c_outro.button("Encerrado por outro", key=f"outro_orf_{_id_html(sol_orf)}",
                           use_container_width=True, help="Encerrado por outro colaborador (sem tempo)",
                           on_click=encerrado_por_outro, args=(colab, info_orf))

    def modo_da_linha(l):
        r = regs_os.get(l["solicitacao"])
        st_os = status_registro(r) if r else None
        if l["solicitacao"] == vez:
            return ("andamento" if st_os == "andamento" else "vez"), st_os
        if st_os == "aguardando":
            return "aguardando", st_os
        if l["dev00"] and st_os not in ("feito", "outro", "andamento"):
            return "aguardando", st_os  # Devolucao com #00: aguardando direto
        return None, st_os

    def desenhar(lista, chave, sem_animacao=False):
        """Desenha a tabela (moldura + cabecalho fixo + linhas). chave: prefixo
        dos containers (hub_fila ou hub_fila2, os dois com o mesmo estilo)."""
        with st.container(key=chave):
            with st.container(height=FILA_ALTURA, border=False, key=f"{chave}_corpo"):
                # Cabecalho dentro da area rolavel (fixo no topo): assim ele tem a
                # mesma largura das linhas, mesmo com a barra de rolagem aparecendo
                st.markdown(
                    '<div class="hub-fila-grid hub-fila-cab"><div>#</div><div>Nº Solicitação</div><div>Nº Ligação</div>'
                    '<div>Tipo de Solicitação</div><div>Data Trâmite</div><div>SCAE</div><div>Status</div></div>',
                    unsafe_allow_html=True,
                )
                if not lista:
                    st.markdown('<div class="hub-fila-grid hub-fila-linha"><div></div>'
                                '<div style="grid-column: 2 / -1; text-align: left; color: rgba(22, 32, 63, 0.5);">'
                                'Nenhuma OS aqui.</div></div>', unsafe_allow_html=True)
                bloco = []  # linhas sem botoes juntadas num so HTML (mais leve)
                for l in lista:
                    modo, st_os = modo_da_linha(l)
                    voltou = l["solicitacao"] in voltaram and st_os != "andamento"
                    if modo is None:
                        bloco.append(_fila_linha_html(l, regs_os, voltou))
                        continue
                    if bloco:
                        st.markdown("".join(bloco), unsafe_allow_html=True)
                        bloco = []
                    _fila_linha_botoes(l, colab, modo, voltou, sem_animacao=sem_animacao)
                if bloco:
                    st.markdown("".join(bloco), unsafe_allow_html=True)

    if colab not in COLABS_ABA_AGUARDANDO:
        desenhar(linhas, "hub_fila")
        return

    # Clever (muitas Devolucoes aguardando retorno): duas abas. A fila fica leve
    # e as aguardando ficam a parte, paginadas, com busca e sem animacao.
    aguardando = [l for l in linhas if modo_da_linha(l)[0] == "aguardando"]
    fila = [l for l in linhas if modo_da_linha(l)[0] != "aguardando"]
    aba_fila, aba_esp = st.tabs([f"Fila ({len(fila)})", f"Aguardando retorno ({len(aguardando)})"])
    with aba_fila:
        desenhar(fila, "hub_fila")
    with aba_esp:
        c_busca, c_pag = st.columns([3, 1], vertical_alignment="bottom")
        busca = c_busca.text_input("Buscar", key=f"busca_esp_{_id_html(colab)}",
                                   placeholder="Buscar por Nº da solicitação ou da ligação",
                                   label_visibility="collapsed").strip()
        if busca:
            aguardando = [l for l in aguardando if busca in l["solicitacao"] or busca in l["ligacao"]]
        paginas = max(1, math.ceil(len(aguardando) / ESP_POR_PAGINA))
        pagina = c_pag.selectbox("Página", list(range(1, paginas + 1)),
                                 format_func=lambda p: f"Página {p} de {paginas}",
                                 key=f"pag_esp_{_id_html(colab)}_{busca}",
                                 label_visibility="collapsed")
        ini = (pagina - 1) * ESP_POR_PAGINA
        desenhar(aguardando[ini:ini + ESP_POR_PAGINA], "hub_fila2", sem_animacao=True)
        if len(aguardando) > ESP_POR_PAGINA:
            st.caption(f"Mostrando {ini + 1}–{min(ini + ESP_POR_PAGINA, len(aguardando))} de "
                       f"{len(aguardando)} OS aguardando retorno.")


def fmt_duracao(segundos):
    """125 -> '2min 05s'; 3700 -> '1h 01min'."""
    if segundos is None:
        return "-"
    segundos = int(segundos)
    h, resto = divmod(segundos, 3600)
    m, s = divmod(resto, 60)
    if h:
        return f"{h}h {m:02d}min"
    if m:
        return f"{m}min {s:02d}s"
    return f"{s}s"


def limpar_redistribuicao(ausente):
    """Esquece os donos fixados das OS que sairam deste colaborador."""
    with _trava_redistribuicao():
        fixos = load_redistribuicao()
        restantes = {k: v for k, v in fixos.items() if v.get("ausente") != ausente}
        if len(restantes) != len(fixos):
            save_redistribuicao(restantes)


def atribuir_uma_vez(os_df, candidatos, ausente):
    """Dono de cada OS redistribuida, sorteado uma vez so e guardado.

    OS que ja tem dono (ainda na equipe) continua com ele. So as OS novas
    sao repartidas, sempre para quem esta com menos OS do ausente, em ordem
    de tramite. Retorna uma Series (mesmo indice de os_df) com o dono.
    """
    chaves = os_df["Nº da Solicitação"].map(_chave_os)
    with _trava_redistribuicao():
        fixos = load_redistribuicao()
        carga = {c: 0 for c in candidatos}
        for ch in chaves:
            dono = fixos.get(ch, {}).get("dono")
            if dono in carga:
                carga[dono] += 1
        mudou = False
        ordem = chaves.loc[os_df.sort_values("Data Tramite").index]
        for ch in ordem:
            if fixos.get(ch, {}).get("dono") in carga:
                continue
            dono = min(candidatos, key=lambda c: carga[c])
            fixos[ch] = {"dono": dono, "ausente": ausente}
            carga[dono] += 1
            mudou = True
        if mudou:
            save_redistribuicao(fixos)
    return chaves.map(lambda ch: fixos[ch]["dono"])


def _nos_dias(df, dias):
    """Mascara das OS cujo tramite cai num dos dias (AAAA-MM-DD). Sem dias = todas."""
    if not dias:
        return pd.Series(True, index=df.index)
    return df["Data Tramite"].dt.strftime("%Y-%m-%d").isin(list(dias))


def _dos_tipos(df, tipos):
    """Mascara das OS dos tipos escolhidos (aceita BACKLOG). Sem tipos = todas."""
    if not tipos:
        return pd.Series(True, index=df.index)
    return mascara_tipos(df["Tipo de Solicitação"], tipos)


def _codigo_inicial(valor):
    """Pega o codigo numerico que abre o campo: '106008' ou '106008 - ERRO...'."""
    m = re.match(r"\s*(\d{4,8})\b", str(valor))
    return m.group(1) if m else None


def detectar_coluna_codigo(df):
    """Descobre em qual coluna vem o codigo do tipo de servico.

    A extracao do SCAE pode trazer o codigo numa coluna propria ou junto do
    nome do tipo. Procuramos a coluna que contenha os codigos de regra
    exclusiva e tenha poucos valores distintos (tipo de servico e uma lista
    curta; numero de OS nao e).
    """
    # 106008 (Erro de Leitura) e 206006 (Disp. Esgoto) sao tipos frequentes:
    # servem so para achar a coluna, sem regra de roteamento propria.
    procurados = {c for c in DIVISAO_TIPOS if c.isdigit()}
    melhor, menos_unicos = None, None
    for col in df.columns:
        try:
            unicos = df[col].dropna().unique()
        except Exception:
            continue
        if len(unicos) == 0 or len(unicos) > 300:
            continue
        codigos = {_codigo_inicial(v) for v in unicos}
        if codigos & procurados:
            if melhor is None or len(unicos) < menos_unicos:
                melhor, menos_unicos = col, len(unicos)
    return melhor


# Usado so quando a extracao nao traz o codigo: identifica pelo nome do tipo.
_TEXTO_DOS_CODIGOS = {
    "112001": lambda t: "devolucao" in t and "valor" in t,
    "206004": lambda t: "cancelamento" in t and "fatura" in t and "service now" in t,
    "306006": lambda t: "retificacao" in t and "fatura" in t and "grandes" in t,
}


def sem_codigos_so_do_dono(df):
    """Tira as OS de CODIGOS_SO_DO_DONO (usado na visao 'Todos')."""
    if df is None or df.empty:
        return df
    codigos, _col = serie_codigos(df)
    return df[~codigos.isin(CODIGOS_SO_DO_DONO)]


def serie_codigos(df):
    """(codigo do tipo de servico por linha, coluna usada).

    Se a extracao nao trouxer o codigo, deduz pelo nome do tipo de servico.
    """
    col = detectar_coluna_codigo(df)
    if col is not None:
        return df[col].map(_codigo_inicial), col

    if "Tipo de Solicitação" in df.columns:
        txt = df["Tipo de Solicitação"].map(norm_cidade)

        def pelo_nome(t):
            for cod, casa in _TEXTO_DOS_CODIGOS.items():
                if casa(t):
                    return cod
            return None

        return txt.map(pelo_nome), None

    return pd.Series(None, index=df.index, dtype="object"), None


STATUS_AGUARDANDO_RETORNO = "Aguardando Retorno"


def aplicar_status(df):
    """Cria a coluna Status.

    Vale para todos os tipos de solicitacao e todos os colaboradores: se o
    Parecer Tecnico contiver o marcador #00, o status fica 'Aguardando
    Retorno'. Sem o marcador, a OS fica sem status.
    """
    df = df.copy()
    df["Status"] = ""
    if "Parecer Técnico" not in df.columns:
        return df
    # #00 nao seguido de outro digito, para nao casar com #001, #002, etc.
    tem_marcador = df["Parecer Técnico"].astype(str).str.contains(r"#00(?!\d)", regex=True, na=False)
    df.loc[tem_marcador, "Status"] = STATUS_AGUARDANDO_RETORNO
    return df


def codigos_roteamento(df):
    """Codigo do tipo de servico de cada OS, para a DIVISAO_TIPOS. A Transferencia
    de Debitos (sem codigo conhecido) e reconhecida pelo nome."""
    codigos, _col = serie_codigos(df)
    codigos = codigos.copy()
    if "Tipo de Solicitação" in df.columns:
        nome = df["Tipo de Solicitação"].map(norm_tipo)
        codigos[nome.str.contains("transferencia de debito", na=False)] = COD_TRANSFERENCIA
        # Erro de Leitura tambem pelo nome: se o codigo vier vazio ou mudar, a
        # OS nao fica sem responsavel
        codigos[nome.str.contains("retificacao de fatura erro de leitura", na=False)] = "106008"
    return codigos


def zona_para_divisao(df):
    """Zona de cada OS para achar o dono: a 'Zona Ligacao'; se vier vazia, a
    zona dentro do 'Setor Comercial' (2o ao 4o digito, ex.: 1089... = zona 89)."""
    zona = pd.to_numeric(df["Zona Ligacao"], errors="coerce") if "Zona Ligacao" in df.columns \
        else pd.Series(float("nan"), index=df.index)
    if "Setor Comercial" in df.columns and zona.isna().any():
        setor = df["Setor Comercial"].astype(str).str.replace(r"\D", "", regex=True)
        do_setor = pd.to_numeric(setor.where(setor.str.len() >= 4).str[1:4], errors="coerce")
        zona = zona.fillna(do_setor)
    return zona


def dono_base(df):
    """Responsavel de cada OS pela DIVISAO_TIPOS (tipo + zona), antes das
    ausencias. Nos tipos divididos por zona, zona fora das listas usa a regional
    da cidade (DIVISAO_POR_REGIONAL) e, sem regional, o RESPONSAVEL_SEM_REGIONAL.
    None = tipo sem dono."""
    codigos = codigos_roteamento(df)
    zona = zona_para_divisao(df)
    regional = zona.map(lambda z: ZONA_REGIONAL.get(int(z)) if pd.notna(z) else None)
    dono = pd.Series(None, index=df.index, dtype="object")
    for cod, regra in DIVISAO_TIPOS.items():
        do_tipo = codigos == cod
        if not do_tipo.any():
            continue
        if isinstance(regra, dict):  # dividido por zona
            for colab, zonas in regra.items():
                dono[do_tipo & zona.isin(zonas)] = colab
            sem_dono = do_tipo & dono.isna()
            if sem_dono.any():
                por_regional = regional[sem_dono].map(DIVISAO_POR_REGIONAL.get(cod, {}))
                dono[sem_dono] = por_regional.fillna(RESPONSAVEL_SEM_REGIONAL)
        else:  # fila estadual
            dono[do_tipo] = regra
    return dono


def distribute_os(df):
    """Distribui as OS por colaborador pela DIVISAO_TIPOS (tipo + zona) e
    aplica as ausencias da Cobertura de Ausencias."""
    if not COLABORADORES_ZONAS:
        st.warning("Nenhum colaborador cadastrado. Preencha a DIVISAO_TIPOS no codigo.")
        return {}

    absence = load_absence_config()
    dono = dono_base(df)
    ausentes = {c: absence[c] for c in COLABORADORES_ZONAS if c in absence}
    active_collabs = [c for c in COLABORADORES_ZONAS if c not in ausentes]

    distribution = {c: df[dono == c] for c in active_collabs}

    for colab, cfg in ausentes.items():
        dias = set(cfg.get("dias") or [])     # dias de tramite; vazio = todos
        tipos = list(cfg.get("tipos") or [])  # tipos de servico; vazio = todos
        parcial = bool(dias or tipos)
        meus = df[dono == colab]
        sai = _nos_dias(meus, dias) & _dos_tipos(meus, tipos)
        if parcial:  # ausente so em alguns dias/tipos: fica com o resto
            distribution[colab] = meus[~sai]
        os_ausente = meus[sai]
        if os_ausente.empty:
            continue
        alvo = cfg.get("redirect_to")
        if alvo and alvo in active_collabs:
            distribution[alvo] = pd.concat([distribution[alvo], os_ausente])
        else:
            # "Distribuir para todos", ou o colega escolhido tambem esta ausente
            # ou saiu da equipe: reparte entre os ativos, para nao perder as OS
            active_list = [c for c in active_collabs if c not in FORA_DA_REDISTRIBUICAO]
            if not active_list:  # ninguem elegivel: nao perde as OS
                active_list = list(active_collabs)
            if active_list:
                # Reparte uma vez so: cada OS fica com o mesmo dono nas
                # proximas extracoes (evita duas pessoas na mesma OS)
                donos = atribuir_uma_vez(os_ausente, active_list, colab)
                for ac in active_list:
                    distribution[ac] = pd.concat([distribution[ac], os_ausente[donos == ac]])
            else:  # equipe toda ausente: as OS continuam com o dono
                distribution[colab] = meus

    # A numeracao recomeca a cada ano: mesmo numero em anos diferentes = outra OS
    chave = [c for c in ("Ano Solicitação", "Nº da Solicitação") if c in df.columns]
    for colab in distribution:
        distribution[colab] = distribution[colab].drop_duplicates(subset=chave)

    return distribution


# Colunas que aparecem na tabela da tela e saem no Excel, nesta ordem.
# A extracao do SCAE traz muita coluna que o pessoal nao usa.
COLUNAS_EXPORT = [
    "Nº da Solicitação", "Nº Ligação", "Zona Ligacao",
    "Tipo de Solicitação", "Status", "Data Tramite", "Data Pedido",
]
COLUNAS_DATA = ["Data Tramite", "Data Pedido"]


def colunas_visiveis(df):
    """COLUNAS_EXPORT presentes no df, omitindo Status quando esta todo vazio."""
    cols = [c for c in COLUNAS_EXPORT if c in df.columns]
    if "Status" in cols:
        tem_status = df["Status"].astype(str).str.strip().ne("").any()
        if not tem_status:
            cols.remove("Status")
    return cols


# ---------------------------------------------------------------------------
# Faixas de atraso: dias em aberto = hoje - Data Tramite (mesma conta do TMAX;
# o dia de hoje nao conta). Para mudar a faixa, edite o limite abaixo.
# ---------------------------------------------------------------------------
ATRASO_LIMITE = 5   # ate 5 dias em aberto: verde; acima de 5: vermelho
COR_ATRASO = {"verde": "#35B9A6", "vermelho": "#E8615F", "laranja": "#F39232"}
# Devolucao de Valores - Ligacao (fila do Clever) tem prazo proprio de 10 dias:
# fica fora do TMAX do card e do vermelho do grafico; o dia que so tem
# Devolucao atrasada aparece em laranja, e a barra dela mostra o TMAX proprio.
CODIGO_DEVOLUCAO = "112001"
PRAZO_DEVOLUCAO = 10


def dias_em_aberto(datas):
    """Serie de dias em aberto (inteiro) a partir da Data Tramite; futuro = 0."""
    hoje = pd.Timestamp(datetime.now(BR_TZ).date())
    dias = (hoje - pd.to_datetime(datas, errors="coerce").dt.normalize()).dt.days
    return dias.clip(lower=0)


def faixa_atraso(dias, limite=ATRASO_LIMITE):
    """'verde' ou 'vermelho' conforme os dias em aberto (None se vazio)."""
    if dias is None or pd.isna(dias):
        return None
    return "verde" if dias <= limite else "vermelho"


def eh_devolucao(df):
    """True nas OS de Devolucao de Valores - Ligacao (codigo 112001)."""
    if df is None or df.empty:
        return pd.Series(False, index=getattr(df, "index", None), dtype=bool)
    codigos, _col = serie_codigos(df)
    return codigos.eq(CODIGO_DEVOLUCAO)


def legenda_atraso(com_devolucao=False):
    """Legenda discreta das faixas de atraso: '> 5 dias' [degrade] '<= 5 dias',
    alinhada a direita, no mesmo sentido do grafico (antigo a esquerda).
    com_devolucao: acrescenta o laranja dos dias so de Devolucao de Valores."""
    verm, verde, laranja = COR_ATRASO["vermelho"], COR_ATRASO["verde"], COR_ATRASO["laranja"]
    extra = ""
    if com_devolucao:
        extra = ('<span style="display:inline-flex;align-items:center;gap:8px;margin-right:14px">'
                 f'<span style="width:14px;height:3px;border-radius:3px;background:{laranja}"></span>'
                 'só devolução de valores</span>')
    return (
        '<div style="display:flex;justify-content:flex-end;align-items:center;gap:8px;'
        'font-size:11px;letter-spacing:0.02em;color:rgba(22, 32, 63, 0.45);margin:0 4px 2px 0">'
        + extra
        + f'<span>acima de {ATRASO_LIMITE} dias</span>'
        '<span style="width:44px;height:3px;border-radius:3px;'
        f'background:linear-gradient(90deg,{verm},{verde})"></span>'
        f'<span>até {ATRASO_LIMITE} dias</span></div>'
    )


def curva_suave(ys, passos=24):
    """Pontos de uma curva suave (Catmull-Rom) passando por (0, y0), (1, y1)...

    Usada no grafico do Tramite no lugar do spline do Plotly, para a linha
    poder ser pintada em pedacos (degrade de cor) sem mudar o formato.
    """
    n = len(ys)
    if n < 2:
        return [0.0] * n, [float(y) for y in ys]
    xs_out, ys_out = [], []
    for i in range(n - 1):
        p0 = ys[i - 1] if i > 0 else ys[i]
        p1, p2 = ys[i], ys[i + 1]
        p3 = ys[i + 2] if i + 2 < n else ys[i + 1]
        for k in range(passos):
            t = k / passos
            y = 0.5 * (2 * p1 + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t ** 2
                       + (-p0 + 3 * p1 - 3 * p2 + p3) * t ** 3)
            xs_out.append(i + t)
            ys_out.append(y)
    xs_out.append(float(n - 1))
    ys_out.append(float(ys[-1]))
    return xs_out, ys_out


def _hex_rgb(cor):
    cor = cor.lstrip("#")
    return tuple(int(cor[i:i + 2], 16) for i in (0, 2, 4))


def mistura_cor(cor_a, cor_b, t, alfa=1.0):
    """Cor entre cor_a (t=0) e cor_b (t=1), como rgba."""
    a, b = _hex_rgb(cor_a), _hex_rgb(cor_b)
    r, g, bl = (round(a[i] + (b[i] - a[i]) * t) for i in range(3))
    return f"rgba({r},{g},{bl},{alfa})"


def estilo_celula_atraso(dias, limite=ATRASO_LIMITE):
    """Estilo da coluna 'Dias em aberto' na tabela de Detalhamento."""
    cor = COR_ATRASO.get(faixa_atraso(dias, limite))
    if not cor:
        return ""
    return f"color: {cor}; font-weight: 700; background-color: {cor}1F"


# Streamlit novo aceita uma funcao no download_button: o Excel so e gerado
# quando alguem clica em baixar (antes era gerado a cada clique na tela).
DOWNLOAD_SOB_DEMANDA = "deferred data generation" in (st.download_button.__doc__ or "")


def dados_download(gerar):
    """gerar: funcao sem argumentos que devolve os bytes do arquivo."""
    return gerar if DOWNLOAD_SOB_DEMANDA else gerar()


def to_excel_download(df):
    """Exporta so as colunas da tela, na mesma ordem e ordenadas por tramite.

    As datas saem como data de verdade (nao texto), para continuar dando
    para ordenar e filtrar no Excel, com a aparencia dd/mm/aaaa hh:mm.
    """
    cols = colunas_visiveis(df)
    saida = df[cols].copy() if cols else df.copy()
    if "Data Tramite" in saida.columns:
        saida = saida.sort_values("Data Tramite", ascending=True)

    output = BytesIO()
    # datetime_format no writer: o pandas escreve cada celula de data com
    # formato proprio, que vence o formato da coluna.
    with pd.ExcelWriter(output, engine="xlsxwriter",
                        datetime_format="dd/mm/yyyy hh:mm") as writer:
        saida.to_excel(writer, index=False, sheet_name="OS")
        aba = writer.sheets["OS"]
        for i, col in enumerate(saida.columns):
            # pandas 3: astype(str) preserva NA, entao uma coluna toda vazia
            # devolve NaN aqui e o xlsxwriter rejeita a largura.
            maior = saida[col].astype(str).str.len().max()
            if pd.isna(maior):
                maior = 0
            larg = min(max(int(maior), len(str(col))) + 2, 50)
            if col in COLUNAS_DATA:
                larg = max(larg, 18)
            aba.set_column(i, i, larg)
    return output.getvalue()


# Icones de linha (estilo Lucide), desenhados em SVG para herdar a cor do texto.
ICONES = {
    "clipboard": '<rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="M12 11h4"/><path d="M12 16h4"/><path d="M8 11h.01"/><path d="M8 16h.01"/>',
    "pin": '<path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0"/><circle cx="12" cy="10" r="3"/>',
    "layers": '<path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
    "calendar": '<path d="M8 2v4"/><path d="M16 2v4"/><rect width="18" height="18" x="3" y="4" rx="2"/><path d="M3 10h18"/>',
    "alarm": '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2"/><path d="M5 3 2 6"/><path d="m22 6-3-3"/>',
    "activity": '<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>',
    "table": '<path d="M12 3v18"/><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M3 9h18"/><path d="M3 15h18"/>',
    "map": '<path d="M14.106 5.553a2 2 0 0 0 1.788 0l3.659-1.83A1 1 0 0 1 21 4.619v12.764a1 1 0 0 1-.553.894l-4.553 2.277a2 2 0 0 1-1.788 0l-4.212-2.106a2 2 0 0 0-1.788 0l-3.659 1.83A1 1 0 0 1 3 19.381V6.618a1 1 0 0 1 .553-.894l4.553-2.277a2 2 0 0 1 1.788 0z"/><path d="M15 5.764v15"/><path d="M9 3.236v15"/>',
    "building": '<path d="M6 22V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v18Z"/><path d="M6 12H4a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2"/><path d="M18 9h2a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-2"/><path d="M10 6h4"/><path d="M10 10h4"/><path d="M10 14h4"/><path d="M10 18h4"/>',
    "users": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "check": '<path d="M21.801 10A10 10 0 1 1 17 3.335"/><path d="m9 11 3 3L22 4"/>',
    "history": '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>',
    "shield": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>',
    "upload": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/>',
}


def svg_icon(nome, tam=18):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{tam}" height="{tam}" '
            'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{ICONES[nome]}</svg>')


def render_metric_card(icon, value, label, accent):
    """Card de indicador em vidro; accent: teal, ice, slate, orange ou red."""
    return (f'<div class="hub-kpi hub-kpi--{accent}">'
            f'<div class="hub-kpi__icon">{svg_icon(icon)}</div>'
            f'<div class="hub-kpi__value">{value}</div>'
            f'<div class="hub-kpi__label" title="{_esc(label)}">{_esc(label)}</div></div>')


def render_kpi(icon, rotulo, valor, accent, unidade="", detalhe="", variante="main", extra_html=""):
    """Cartao de indicador (cards do Acompanhamento).
    variante: "main" (OS's em aberto, TMAX e Dia mais atrasado), "alerta" (TMAX
    acima de 5 dias, em vermelho) ou "mini" (Cidade e Tipos, mais discretos).
    Sem detalhe, fica um espaco vazio no lugar para o numero alinhar com os
    outros cartoes.
    accent: teal, orange, red, navy ou slate."""
    unid = f'<small>{_esc(unidade)}</small>' if unidade else ""
    det = (f'<div class="hub-k__detalhe" title="{_esc(detalhe)}">{_esc(detalhe)}</div>'
           if detalhe else '<div class="hub-k__detalhe hub-k__detalhe--vazio">&nbsp;</div>')
    if extra_html:  # ex.: barrinha dos tipos, no lugar da etiqueta
        det = extra_html
    return (f'<div class="hub-k hub-k--{variante} hub-k--{accent}">'
            f'<div class="hub-k__topo"><span class="hub-k__icone">{svg_icon(icon, 16)}</span>'
            f'<span class="hub-k__rotulo">{_esc(rotulo)}</span></div>'
            f'<div class="hub-k__valor" title="{valor}">{valor}{unid}</div>{det}</div>')


def tabela_tempos_html(res, campo, nome_col):
    """Tabela da aba Tempos de Analise (por tipo ou por colaborador).

    res: colunas [campo, OS, medio, min, max] em segundos. A barrinha embaixo do
    tempo medio compara as linhas entre si (a mais demorada enche a barra)."""
    maior = float(res["medio"].max() or 1)
    linhas = []
    for i, r in enumerate(res.itertuples(index=False)):
        nome = str(getattr(r, campo))
        larg = max(6.0, float(r.medio) / maior * 100) if maior else 0
        linhas.append(
            f'<tr style="--i:{i}">'
            f'<td class="hub-tt__nome" title="{_esc(nome)}">{_esc(nome)}</td>'
            f'<td class="hub-tt__os"><span>{fmt_int(r.OS)}</span></td>'
            f'<td class="hub-tt__medio"><b>{fmt_duracao(r.medio)}</b>'
            f'<i class="hub-tt__barra"><i style="width:{larg:.1f}%"></i></i></td>'
            f'<td class="hub-tt__min">{fmt_duracao(r.min)}</td>'
            f'<td class="hub-tt__max">{fmt_duracao(r.max)}</td></tr>'
        )
    return ('<div class="hub-tt-wrap"><table class="hub-tt"><thead><tr>'
            f'<th>{_esc(nome_col)}</th><th>OS</th><th>Tempo médio</th>'
            '<th>Mais rápida</th><th>Mais demorada</th></tr></thead>'
            f'<tbody>{"".join(linhas)}</tbody></table></div>')


def suspeitas_html(df):
    """Lista das OS com tempo suspeito (aba Tempos de Analise): ligacao com
    link para o SCAE, solicitacao, colaborador, tipo, cidade, hora e tempo."""
    def _txt(v):
        return _esc(str(v)) if pd.notna(v) and str(v).strip() else "-"

    # (titulo, largura, alinhamento)
    colunas = (("Ligação", 11, "left"), ("Solicitação", 11, "left"), ("Colaborador", 23, "left"),
               ("Tipo de solicitação", 26, "left"), ("Cidade", 13, "left"),
               ("Feito às", 9, "right"), ("Tempo", 7, "right"))
    cab = "".join(f'<th style="width:{larg}%;text-align:{alin}">{nome}</th>'
                  for nome, larg, alin in colunas)
    linhas = []
    for i, r in enumerate(df.to_dict("records")):
        lig = _chave_os(r.get("ligacao"))
        if lig and lig.lower() not in ("nan", "none"):
            lig_html = (f'<a href="{_esc(link_scae(lig))}" target="_blank" rel="noopener" '
                        f'title="Abrir a ligação no SCAE">{_esc(lig)}</a>')
        else:
            lig_html = "-"
        fim = pd.to_datetime(r.get("fim"), errors="coerce")
        valores = (lig_html, _txt(r.get("solicitacao")), _txt(r.get("colaborador")),
                   _txt(r.get("tipo")), _txt(r.get("cidade")),
                   fim.strftime("%H:%M:%S") if pd.notna(fim) else "-",
                   f'<b style="color:#D9443F">{fmt_duracao(r["duracao_seg"])}</b>')
        celulas = "".join(
            f'<td style="text-align:{alin};overflow:hidden;text-overflow:ellipsis"'
            + (f' title="{v}"' if nome in ("Colaborador", "Tipo de solicitação", "Cidade") else "")
            + f'>{v}</td>'
            for (nome, _, alin), v in zip(colunas, valores))
        linhas.append(f'<tr style="--i:{i}">{celulas}</tr>')
    return (f'<div class="hub-tt-wrap"><table class="hub-tt"><thead><tr>{cab}</tr></thead>'
            f'<tbody>{"".join(linhas)}</tbody></table></div>')


def panel_header(titulo, icon, chip=None, variante=None, chip_accent=False):
    """Cabecalho de painel: icone + titulo a esquerda, chip de contexto a direita.

    variante="card" transforma a coluna em painel; "tab" transforma a aba.
    """
    classe = "hub-ph" + (f" hub-ph--{variante}" if variante else "")
    chip_html = ""
    if chip:
        classe_chip = "hub-chip hub-chip--accent" if chip_accent else "hub-chip"
        ponto = '<span class="hub-chip__dot"></span>' if chip_accent else ""
        chip_html = f'<span class="{classe_chip}">{ponto}{chip}</span>'
    return (f'<div class="{classe}"><div class="hub-ph__title">'
            f'<span class="hub-ph__icon">{svg_icon(icon, 16)}</span>'
            f'<span>{_esc(titulo)}</span></div>{chip_html}</div>')


def fmt_int(n):
    return f"{int(n):,}".replace(",", ".")


def barras_html(itens, total, cor=None, destaque=None):
    """Barras horizontais no padrao de 'Distribuicao por Tipo de Servico'.

    itens: [(rotulo, qtd)] na ordem de exibicao. cor: troca o preenchimento
    padrao (laranja). destaque: so esse rotulo fica aceso, os demais apagados.
    """
    maior = max((q for _, q in itens), default=1) or 1
    barras = []
    for i, (rotulo, qtd) in enumerate(itens):
        pct = (qtd / total) * 100 if total > 0 else 0
        largura = (qtd / maior) * 100
        estilo_fill = f"width:{largura:.2f}%" + (f";background:{cor}" if cor else "")
        apagado = destaque is not None and rotulo != destaque
        estilo_bar = f"--i:{i}" + (";filter:saturate(0.3) brightness(0.6)" if apagado else "")
        barras.append(
            f'<div class="hub-bar" style="{estilo_bar}">'
            '<div class="hub-bar__row">'
            f'<span class="hub-bar__name">{_esc(str(rotulo))}</span>'
            f'<span class="hub-bar__val">{fmt_int(qtd)}<em>{pct:.1f}%</em></span>'
            '</div>'
            f'<div class="hub-bar__track"><div class="hub-bar__fill" style="{estilo_fill}"></div></div>'
            '</div>'
        )
    return '<div class="hub-bars">' + "".join(barras) + "</div>"


PLOT_FONT = "Plus Jakarta Sans, Inter, Segoe UI, sans-serif"


def estilo_grafico(fig, **layout):
    """Acabamento comum dos graficos: fundo transparente, eixos discretos, tooltip escuro."""
    fig.update_layout(
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
        font=dict(family=PLOT_FONT, color="#55618A", size=12),
        hoverlabel=dict(
            bgcolor="#26317F",
            bordercolor="#26317F",
            font=dict(family=PLOT_FONT, color="#FFFFFF", size=12),
        ),
        **layout,
    )
    return fig


# ---------------------------------------------------------------------------
# Estado da sessao
# ---------------------------------------------------------------------------
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
if "is_admin" not in st.session_state:
    st.session_state.is_admin = False
# Solta a tela anterior desta pessoa. Normalmente ela ja foi solta no fim da
# execucao; aqui pega as que foram interrompidas por outro clique.
if st.session_state.get("_tela_anterior") is not None:
    soltar_tela(st.session_state["_tela_anterior"])
st.session_state["_tela_anterior"] = globals()

if "df_loaded" not in st.session_state:
    st.session_state.df_loaded = None
if "df_encerradas" not in st.session_state:
    st.session_state.df_encerradas = None
if "col_encerramento" not in st.session_state:
    st.session_state.col_encerramento = None
ajustar_encerradas()  # encerradas so na memoria de quem esta como admin

# ---------------------------------------------------------------------------
# Logo (carregada uma vez e cacheada)
# ---------------------------------------------------------------------------
LOGO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo-hub-operacional.png")
ICONE_FAT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo-sidebar.png")
GEOJSON_RS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "rs_municipios.json")

# Paleta do mapa (validada contra a superficie #16203F)
# Marinho -> azul vivo. O topo para em #2367c4 de proposito: acima disso o
# texto branco dos nomes das cidades deixa de ser legivel sobre o preenchimento.
MAPA_RAMPA = ["#15406e", "#18477c", "#1a4d8a", "#1c5cab", "#2060b8", "#2367c4"]
MAPA_SLOTS = ["#3987e5", "#d95926", "#199e70", "#c98500",
              "#d55181", "#008300", "#9085e9", "#e66767",
              "#1f9aa6", "#6f6fd0", "#a8742a", "#c75bbf"]
MAPA_OUTROS = "#7d8696"
MAPA_VAZIO = "rgba(22, 32, 63, 0.05)"
MAPA_MUDO = "rgba(22, 32, 63, 0.09)"
MAPA_BORDA = "rgba(22, 32, 63, 0.18)"


def norm_cidade(nome: str) -> str:
    """Normaliza nome de cidade para casar com o GeoJSON (sem acento, sem hifen)."""
    s = unicodedata.normalize("NFKD", str(nome))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(s.lower().replace("-", " ").split())


def norm_login(valor) -> str:
    """Normaliza login de usuario (ignora . _ - espaco e caixa) para comparar.

    Ex.: 'CLEVER.JUNIOR' e 'CLEVER_JUNIOR' viram 'cleverjunior'.
    """
    s = unicodedata.normalize("NFKD", str(valor))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[._\s-]+", "", s.strip().lower())


# Logins da equipe normalizados, para filtrar encerradas por quem esta na
# distribuicao (desconsidera usuarios divergentes).
LOGINS_EQUIPE = {norm_login(v) for v in EQUIPE_LOGINS.values()}


def norm_tipo(tipo) -> str:
    """Normaliza o nome do tipo de servico: sem acento, caixa, pontuacao e espacos extras."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", norm_cidade(tipo)).split())


_BACKLOG_NORM = {norm_tipo(t) for t in TIPOS_BACKLOG}


def eh_backlog(tipo) -> bool:
    """True se o tipo de servico faz parte do backlog do Faturamento."""
    return norm_tipo(tipo) in _BACKLOG_NORM


def mascara_tipos(serie, selecionados):
    """Linhas cujo tipo esta entre os selecionados.

    A opcao BACKLOG vale por todos os tipos de TIPOS_BACKLOG; os demais tipos
    escolhidos se somam a ela.
    """
    avulsos = [t for t in selecionados if t != OPCAO_BACKLOG]
    mask = serie.isin(avulsos)
    if OPCAO_BACKLOG in selecionados:
        mask = mask | serie.map(eh_backlog).astype(bool)
    return mask


COL_USUARIO_ENC = "usuario encerramento"
_VAZIOS = {"", "nan", "none", "null", "nat", "-"}


def _col_data_encerramento(df_raw):
    """Acha a coluna de Data Encerramento (nunca Data Pedido)."""
    c = next((c for c in df_raw.columns
              if norm_cidade(c) == "data encerramento"), None)
    if c is None:
        c = next((c for c in df_raw.columns
                  if "data" in norm_cidade(c) and "encerr" in norm_cidade(c)
                  and "pedido" not in norm_cidade(c)), None)
    return c


def separar_abertas_encerradas(df_raw):
    """Separa o relatorio em (abertas, encerradas, coluna_usuario).

    Regra: tem Data Encerramento preenchida => encerrada; senao => em aberto.
    A coluna de usuario (Usuario Encerramento) e retornada so para agrupar as
    encerradas por quem encerrou no painel admin. Se o relatorio nao trouxer a
    Data Encerramento, cai no antigo criterio (Usuario Encerramento preenchido).
    """
    col_usuario = next((c for c in df_raw.columns
                        if norm_cidade(c) == COL_USUARIO_ENC), None)
    col_data = _col_data_encerramento(df_raw)

    if col_data is not None:
        encerrada = pd.to_datetime(df_raw[col_data], errors="coerce").notna()
    elif col_usuario is not None:
        usuario = df_raw[col_usuario].astype(str).str.strip()
        encerrada = ~(df_raw[col_usuario].isna()
                      | usuario.str.lower().isin(_VAZIOS))
    else:
        return df_raw, pd.DataFrame(columns=df_raw.columns), None

    abertas = df_raw[~encerrada].copy()
    encerradas = df_raw[encerrada].copy()
    if col_usuario is not None:
        encerradas[col_usuario] = encerradas[col_usuario].astype(str).str.strip()
    if "Nº da Solicitação" in encerradas.columns:
        encerradas = encerradas.drop_duplicates(subset=["Nº da Solicitação"])
    return abertas, encerradas, col_usuario


_EXIGEM_OCORRENCIA_NORM = {norm_tipo(t) for t in TIPOS_EXIGEM_OCORRENCIA}


def ocultar_sem_ocorrencia(df):
    """Das OS de TIPOS_EXIGEM_OCORRENCIA, deixa so as EXECUTADAS em campo.

    Retorna (df filtrado, qtd ocultada, coluna_encontrada). Se a extracao nao
    trouxer a coluna Ocorrência Encerramento, nada e ocultado.
    """
    col = next((c for c in df.columns
                if norm_tipo(c) == "ocorrencia encerramento"), None)
    if col is None:
        return df, 0, False
    if "Tipo de Solicitação" not in df.columns:
        return df, 0, True
    exige = df["Tipo de Solicitação"].map(norm_tipo).isin(_EXIGEM_OCORRENCIA_NORM)
    # So "EXECUTADO" (com ou sem codigo na frente, ex.: "0-EXECUTADO") libera
    texto = df[col].map(norm_tipo)
    executada = df[col].notna() & texto.str.fullmatch(r"(\d+ )?executad[oa]").fillna(False).astype(bool)
    ocultar = exige & ~executada
    return df[~ocultar].copy(), int(ocultar.sum()), True


@st.cache_data
def load_geojson():
    """Contornos dos 497 municipios do RS (IBGE). Retorna (geojson, key->codigo, codigo->nome)."""
    try:
        with open(GEOJSON_RS, encoding="utf-8") as f:
            geo = json.load(f)
    except Exception:
        return None, {}, {}
    key_to_cod, cod_to_nome = {}, {}
    for feat in geo["features"]:
        p = feat["properties"]
        key_to_cod[p["key"]] = p["codarea"]
        cod_to_nome[p["codarea"]] = p["nome"]
    return geo, key_to_cod, cod_to_nome


def zonas_do_colaborador(colab):
    """Zonas que a pessoa atende."""
    return COLABORADORES_ZONAS.get(colab) or []


def donos_com_cidades():
    """Quem tem cidades proprias - os que aparecem no mapa por responsavel."""
    return sorted(c for c, z in COLABORADORES_ZONAS.items() if z)


def mapa_cores():
    """Cor fixa por colaborador, por ordem alfabetica (nao muda com filtro)."""
    return {n: MAPA_SLOTS[i % len(MAPA_SLOTS)]
            for i, n in enumerate(donos_com_cidades())}


def mapa_resumo(df_src):
    """[(nome, curto, cor, qtd_cidades, qtd_os)] por colaborador, do maior pro menor."""
    geo, key_to_cod, _ = load_geojson()
    if geo is None:
        return []

    zona_colab = {}
    for nome, zonas in COLABORADORES_ZONAS.items():
        for z in zonas:
            zona_colab[z] = nome

    cidades_de, cod_colab = {}, {}
    for z, cidade in ZONA_CIDADE.items():
        cod = key_to_cod.get(norm_cidade(cidade))
        dono = zona_colab.get(z)
        if cod and dono:
            cod_colab[cod] = dono
            cidades_de[dono] = cidades_de.get(dono, 0) + 1

    os_de = {}
    if "Zona Ligacao" in df_src.columns:
        for zona, qtd in df_src["Zona Ligacao"].value_counts().items():
            try:
                z = int(zona)
            except (TypeError, ValueError):
                continue
            dono = zona_colab.get(z)
            if dono:
                os_de[dono] = os_de.get(dono, 0) + int(qtd)

    cor_de = mapa_cores()
    linhas = [
        (n, n.split("(")[0].strip(), cor_de.get(n, MAPA_OUTROS),
         cidades_de.get(n, 0), os_de.get(n, 0))
        for n in donos_com_cidades()
    ]
    linhas.sort(key=lambda r: (-r[4], -r[3]))
    return linhas


def focar_responsavel_no_mapa(nome):
    """Clique num nome da lista de responsaveis (Mapa de Cobertura): o mapa
    passa a mostrar so as cidades dessa pessoa. Clicar de novo volta a todos."""
    atual = st.session_state.get("mapa_resp_foco")
    st.session_state["mapa_resp_foco"] = None if atual == nome else nome


def cidades_do_colaborador(df_src, colab):
    """[(cidade, qtd_os)] em ordem alfabetica - a lista de quem cuida do que."""
    zonas = zonas_do_colaborador(colab)
    os_por_zona = {}
    if "Zona Ligacao" in df_src.columns:
        for zona, qtd in df_src["Zona Ligacao"].value_counts().items():
            try:
                os_por_zona[int(zona)] = int(qtd)
            except (TypeError, ValueError):
                continue
    linhas = {}
    for z in zonas:
        cidade = ZONA_CIDADE.get(z)
        if cidade:
            linhas[cidade] = linhas.get(cidade, 0) + os_por_zona.get(z, 0)
    return sorted(linhas.items(), key=lambda r: norm_cidade(r[0]))


def _pontos(coords):
    if coords and isinstance(coords[0], (int, float)):
        yield coords
    else:
        for c in coords:
            yield from _pontos(c)


@st.cache_data
def mapa_centroides():
    """{codigo: (lon, lat)} - centro aproximado de cada municipio, para rotulos."""
    geo, _, _ = load_geojson()
    if geo is None:
        return {}
    centros = {}
    for feat in geo["features"]:
        pts = list(_pontos(feat["geometry"]["coordinates"]))
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        centros[feat["properties"]["codarea"]] = (
            (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        )
    return centros


def _limites(cods, centros, margem=0.10):
    """Janela de visualizacao que cobre os municipios, com uma folga em volta."""
    pts = [centros[c] for c in cods if c in centros]
    if not pts:
        return None, None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    larg = max(max(xs) - min(xs), 0.5)
    alt = max(max(ys) - min(ys), 0.5)
    folga_x = larg * margem + 0.25
    folga_y = alt * margem + 0.25
    return ([min(xs) - folga_x, max(xs) + folga_x],
            [min(ys) - folga_y, max(ys) + folga_y])


def mapa_layout(fig, lon_range=None, lat_range=None):
    if lon_range and lat_range:
        fig.update_geos(
            visible=False,
            lonaxis_range=lon_range,
            lataxis_range=lat_range,
            projection_type="mercator",
            bgcolor="rgba(0,0,0,0)",
        )
    else:
        fig.update_geos(
            visible=False,
            fitbounds="locations",
            projection_type="mercator",
            bgcolor="rgba(0,0,0,0)",
        )
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=0, r=0, t=0, b=0),
        height=720,
        dragmode="pan",
        showlegend=False,
        font=dict(color="#c3c2b7", size=12),
    )
    return fig


def build_mapa(df_src, foco, modo):
    """Monta o mapa de cobertura do RS.

    Territorio vem de COLABORADORES_ZONAS (fixo); o volume de OS vem de df_src,
    que ja carrega os filtros ativos da tela.
    """
    geo, key_to_cod, cod_to_nome = load_geojson()
    if geo is None:
        return None, "Arquivo de mapa nao encontrado."

    zona_colab = {}
    for nome, zonas in COLABORADORES_ZONAS.items():
        for z in zonas:
            zona_colab[z] = nome

    cod_colab = {}
    for z, cidade in ZONA_CIDADE.items():
        cod = key_to_cod.get(norm_cidade(cidade))
        if cod and z in zona_colab:
            cod_colab[cod] = zona_colab[z]

    if not cod_colab:
        return None, "Nenhuma zona mapeada."

    # OS por municipio, respeitando os filtros da tela
    cod_os = {}
    if "Zona Ligacao" in df_src.columns:
        for zona, qtd in df_src["Zona Ligacao"].value_counts().items():
            try:
                z = int(zona)
            except (TypeError, ValueError):
                continue
            cidade = ZONA_CIDADE.get(z)
            if not cidade:
                continue
            cod = key_to_cod.get(norm_cidade(cidade))
            if cod:
                cod_os[cod] = cod_os.get(cod, 0) + int(qtd)

    todos_cods = [f["properties"]["codarea"] for f in geo["features"]]
    escala = [[i / (len(MAPA_RAMPA) - 1), c] for i, c in enumerate(MAPA_RAMPA)]
    curto = (foco or "").split("(")[0].strip()
    centros = mapa_centroides()

    # Todos os mapas usam o fundo de ruas escuro (Carto Dark Matter, gratuito e
    # sem token), com os municipios pintados por cima, meio transparentes.
    novo = hasattr(go, "Choroplethmap")  # Plotly 5.24+ (MapLibre); senao Mapbox
    Choro = go.Choroplethmap if novo else go.Choroplethmapbox
    Pontos = go.Scattermap if novo else go.Scattermapbox

    def municipios(cods, **kw):
        """Camada de municipios (codarea) sobre o mapa de ruas."""
        return Choro(geojson=geo, featureidkey="properties.codarea", locations=cods,
                     showlegend=False, **kw)

    def finaliza(fig, center=None, zoom=5.6):
        # Veu azul-marinho por baixo das camadas: o mapa de ruas (preto/cinza)
        # fica no mesmo tom do site, e as cores dos colaboradores ficam por cima.
        veu = dict(
            sourcetype="geojson",
            source={"type": "Feature", "properties": {}, "geometry": {
                "type": "Polygon",
                "coordinates": [[[-180, -85], [180, -85], [180, 85], [-180, 85], [-180, -85]]],
            }},
            type="fill", color="#0B2347", opacity=0.55, below="traces",
        )
        visao = dict(style="carto-darkmatter", layers=[veu],
                     center=center or dict(lat=-30.1, lon=-53.3), zoom=zoom)
        fig.update_layout(**({"map": visao} if novo else {"mapbox": visao}))
        fig.update_layout(
            paper_bgcolor="rgba(0,0,0,0)",
            margin=dict(l=0, r=0, t=0, b=0),
            height=720,
            showlegend=False,
            font=dict(color="#c3c2b7", size=12),
            hoverlabel=dict(bgcolor="#16203F", bordercolor="rgba(53, 185, 166, 0.6)",
                            font=dict(color="#16203F", size=12)),
        )
        return fig

    # Contorno discreto de todos os municipios do RS (sem preenchimento)
    base = municipios(
        todos_cods, z=[0] * len(todos_cods),
        colorscale=[[0, "rgba(0,0,0,0)"], [1, "rgba(0,0,0,0)"]], showscale=False,
        marker=dict(line=dict(color="rgba(22, 32, 63, 0.12)", width=0.4)),
        hoverinfo="skip",
    )

    # ---- Colaborador em foco: destaca o territorio dele, esmaece o resto
    if foco in COLABORADORES_ZONAS:
        meus = [c for c, dono in cod_colab.items() if dono == foco]
        outros = [c for c in cod_colab if c not in set(meus)]
        if not meus:
            return None, "Este colaborador nao tem zonas mapeadas."
        fig = go.Figure([base])
        if outros:
            fig.add_trace(municipios(
                outros, z=[0] * len(outros),
                colorscale=[[0, "rgba(22, 32, 63, 0.05)"], [1, "rgba(22, 32, 63, 0.05)"]],
                showscale=False, hoverinfo="skip",
                marker=dict(line=dict(color="rgba(22, 32, 63, 0.10)", width=0.3)),
            ))
        cd = [[cod_to_nome[c], cod_os.get(c, 0)] for c in meus]
        fig.add_trace(municipios(
            meus, z=[cod_os.get(c, 0) for c in meus],
            customdata=cd, colorscale=escala, showscale=True,
            marker=dict(opacity=0.72, line=dict(color="#16203F", width=0.8)),
            colorbar=dict(
                title=dict(text="OS", font=dict(color="#c3c2b7", size=11)),
                tickfont=dict(color="#c3c2b7", size=11),
                thickness=18, len=0.92, x=0.99, y=0.5, yanchor="middle",
                outlinewidth=0, tickformat="d",
            ),
            hovertemplate="<b>%{customdata[0]}</b><br>%{customdata[1]} OS<extra></extra>",
        ))

        # Nomes das cidades sobre o territorio, para saberem quais sao as suas
        com_centro = [c for c in meus if c in centros]
        if com_centro:
            fig.add_trace(Pontos(
                lon=[centros[c][0] for c in com_centro],
                lat=[centros[c][1] for c in com_centro],
                text=[cod_to_nome[c] for c in com_centro],
                mode="text",
                textfont=dict(color="#16203F", size=10),
                textposition="middle center",
                hoverinfo="skip", showlegend=False,
            ))

        # Enquadra as cidades da pessoa (centro + zoom pela extensao)
        lon_r, lat_r = _limites(meus, centros)
        center, zoom = None, 5.6
        if lon_r and lat_r:
            center = dict(lon=sum(lon_r) / 2, lat=sum(lat_r) / 2)
            larg = max(lon_r[1] - lon_r[0], 0.3)
            alt = max(lat_r[1] - lat_r[0], 0.3)
            zoom = max(4.5, min(9.0, math.log2(360 * 900 / (256 * larg)),
                                math.log2(170 * 720 / (256 * alt))))
        total_meu = sum(cod_os.get(c, 0) for c in meus)
        return (finaliza(fig, center, zoom),
                f"{curto}: {len(meus)} cidades, {total_meu} OS")

    # ---- Visao Todos: por responsavel (cada colaborador com sua cor)
    cor_de = mapa_cores()
    por_dono = {}
    for cod, dono in cod_colab.items():
        por_dono.setdefault(dono, []).append(cod)

    fig = go.Figure([base])
    for dono in sorted(por_dono, key=lambda d: -len(por_dono[d])):
        lst = por_dono[dono]
        cor = cor_de.get(dono, MAPA_OUTROS)
        cd = [[cod_to_nome[c], dono.split("(")[0].strip(), cod_os.get(c, 0)] for c in lst]
        fig.add_trace(municipios(
            lst, z=[1] * len(lst), customdata=cd,
            colorscale=[[0, cor], [1, cor]], showscale=False,
            marker=dict(opacity=0.6, line=dict(color="rgba(22, 32, 63, 0.35)", width=0.5)),
            hovertemplate="<b>%{customdata[0]}</b><br>%{customdata[1]}<br>%{customdata[2]} OS<extra></extra>",
        ))
    return finaliza(fig), None

@st.cache_resource
def load_logo(path: str):
    """Carrega a logo e recorta o espaço transparente em volta."""
    try:
        img = Image.open(path).convert("RGBA")
        bbox = img.getchannel("A").getbbox()  # área não transparente
        if bbox:
            img = img.crop(bbox)
        return img
    except Exception:
        return None

@st.cache_resource
def load_logo_centralizada_no_c(path: str, altura_ae: float = 0.25):
    """Centraliza pelo C/CORSAN, ignorando o 'ae' do canto superior direito,
    mas mantendo o 'ae' na imagem (adiciona margem transparente do lado oposto)."""
    try:
        img = Image.open(path).convert("RGBA")
        img = img.crop(img.getchannel("A").getbbox())
        w, h = img.size

        # mede só a parte de baixo, onde o 'ae' não existe
        corpo = img.crop((0, int(h * altura_ae), w, h))
        esq, _, dir_, _ = corpo.getchannel("A").getbbox()
        centro_c = (esq + dir_) / 2

        pad = int(round(abs(w - 2 * centro_c)))
        nova = Image.new("RGBA", (w + pad, h), (0, 0, 0, 0))
        if centro_c < w / 2:            # 'ae' sobra à direita -> margem à esquerda
            nova.paste(img, (pad, 0))
        else:                           # 'ae' sobra à esquerda -> margem à direita
            nova.paste(img, (0, 0))
        return nova
    except Exception:
        return None

# Zona de ligacao -> regional (mesma tabela oficial do Portal Servicos,
# 17/11/2026). Zona fora da tabela = "NAO CLASSIFICADA".
ZONA_REGIONAL = {
    1: "CENTRAL", 2: "CENTRAL", 4: "OESTE", 5: "OESTE", 6: "NORTE", 7: "LESTE",
    8: "NORTE", 9: "SUL", 10: "NORTE", 11: "SUL", 12: "SUL", 13: "CENTRAL",
    14: "SUL", 15: "CENTRAL", 17: "NORTE", 18: "NORTE", 19: "SUL", 20: "CENTRAL",
    21: "NORTE", 22: "OESTE", 23: "NORTE", 24: "SUL", 25: "OESTE", 26: "OESTE",
    27: "SUL", 28: "CENTRAL", 29: "OESTE", 30: "CENTRAL", 31: "LESTE", 32: "NORTE",
    33: "OESTE", 34: "SUL", 35: "NORTE", 36: "OESTE", 37: "NORTE", 38: "SUL",
    39: "OESTE", 40: "CENTRAL", 41: "CENTRAL", 42: "OESTE", 43: "NORTE", 44: "SUL",
    45: "LESTE", 46: "LESTE", 47: "SUL", 48: "CENTRAL", 49: "NORTE", 50: "NORTE",
    51: "CENTRAL", 52: "OESTE", 53: "CENTRAL", 54: "SUL", 55: "OESTE", 56: "SUL",
    57: "LESTE", 58: "NORTE", 59: "CENTRAL", 60: "CENTRAL", 61: "NORTE", 62: "OESTE",
    63: "OESTE", 64: "SUL", 65: "CENTRAL", 66: "SUL", 67: "NORTE", 68: "SUL",
    69: "SUL", 70: "OESTE", 71: "CENTRAL", 72: "SUL", 73: "CENTRAL", 74: "NORTE",
    75: "NORTE", 76: "NORTE", 77: "NORTE", 78: "NORTE", 79: "CENTRAL", 80: "NORTE",
    81: "SUL", 82: "LESTE", 83: "SUL", 84: "NORTE", 85: "SUL", 86: "NORTE",
    87: "CENTRAL", 88: "CENTRAL", 89: "NORTE", 90: "NORTE", 91: "NORTE", 92: "SUL",
    93: "NORTE", 94: "OESTE", 95: "NORTE", 96: "LESTE", 97: "LESTE", 98: "NORTE",
    99: "OESTE", 100: "SUL", 101: "OESTE", 102: "OESTE", 103: "NORTE", 104: "NORTE",
    105: "CENTRAL", 106: "SUL", 107: "CENTRAL", 108: "CENTRAL", 109: "NORTE", 110: "OESTE",
    111: "NORTE", 113: "NORTE", 114: "SUL", 115: "OESTE", 116: "CENTRAL", 117: "NORTE",
    118: "SUL", 119: "CENTRAL", 120: "NORTE", 121: "NORTE", 122: "OESTE", 123: "NORTE",
    124: "NORTE", 125: "NORTE", 127: "CENTRAL", 128: "NORTE", 129: "SUL", 130: "OESTE",
    131: "SUL", 132: "LESTE", 133: "NORTE", 135: "NORTE", 136: "NORTE", 137: "SUL",
    138: "CENTRAL", 139: "NORTE", 140: "NORTE", 141: "NORTE", 143: "LESTE", 144: "NORTE",
    145: "LESTE", 146: "CENTRAL", 147: "NORTE", 148: "CENTRAL", 149: "CENTRAL", 150: "NORTE",
    151: "NORTE", 152: "SUL", 153: "SUL", 154: "CENTRAL", 155: "LESTE", 156: "SUL",
    157: "SUL", 158: "NORTE", 159: "OESTE", 160: "OESTE", 161: "CENTRAL", 162: "OESTE",
    163: "OESTE", 164: "CENTRAL", 165: "SUL", 166: "CENTRAL", 167: "SUL", 168: "NORTE",
    169: "SUL", 170: "NORTE", 171: "NORTE", 173: "OESTE", 174: "CENTRAL", 175: "NORTE",
    176: "NORTE", 177: "CENTRAL", 178: "CENTRAL", 179: "CENTRAL", 180: "CENTRAL", 181: "SUL",
    182: "OESTE", 184: "SUL", 185: "OESTE", 186: "OESTE", 187: "LESTE", 188: "OESTE",
    189: "OESTE", 190: "OESTE", 191: "OESTE", 192: "OESTE", 193: "NORTE", 194: "OESTE", 195: "SUL",
    196: "SUL", 197: "NORTE", 198: "SUL", 199: "OESTE", 200: "NORTE", 201: "OESTE",
    202: "OESTE", 204: "CENTRAL", 205: "SUL", 206: "CENTRAL", 207: "NORTE", 208: "OESTE",
    209: "SUL", 210: "LESTE", 211: "NORTE", 212: "NORTE", 213: "CENTRAL", 214: "NORTE",
    215: "NORTE", 216: "NORTE", 217: "CENTRAL", 218: "CENTRAL", 219: "NORTE", 220: "CENTRAL",
    221: "SUL", 222: "SUL", 223: "SUL", 224: "OESTE", 225: "LESTE", 226: "LESTE",
    227: "LESTE", 228: "SUL", 229: "OESTE", 230: "OESTE", 231: "OESTE", 232: "CENTRAL",
    233: "OESTE", 235: "NORTE", 236: "CENTRAL", 237: "NORTE", 238: "NORTE", 239: "LESTE",
    240: "NORTE", 241: "CENTRAL", 242: "OESTE", 245: "LESTE", 248: "CENTRAL", 249: "SUL",
    250: "CENTRAL", 251: "NORTE", 256: "OESTE", 257: "OESTE", 258: "SUL", 261: "CENTRAL",
    262: "NORTE", 263: "LESTE", 269: "CENTRAL", 270: "NORTE", 272: "LESTE", 275: "SUL",
    276: "SUL", 277: "SUL", 279: "OESTE", 280: "NORTE", 281: "SUL", 283: "SUL",
    284: "CENTRAL", 285: "SUL", 286: "CENTRAL", 289: "NORTE", 292: "SUL", 293: "OESTE",
    294: "LESTE", 295: "NORTE", 296: "OESTE", 297: "NORTE", 298: "LESTE", 299: "NORTE",
    311: "SUL", 403: "SUL", 404: "SUL", 405: "NORTE", 406: "CENTRAL", 408: "NORTE",
    409: "OESTE", 410: "CENTRAL", 411: "OESTE", 412: "NORTE", 413: "NORTE", 414: "LESTE",
    415: "LESTE", 416: "SUL", 418: "NORTE", 419: "NORTE", 420: "NORTE", 421: "NORTE",
    422: "CENTRAL", 423: "SUL", 425: "CENTRAL", 426: "OESTE", 429: "NORTE", 430: "LESTE",
    432: "CENTRAL", 433: "OESTE", 435: "NORTE", 438: "OESTE", 439: "SUL", 441: "OESTE",
    442: "OESTE", 443: "OESTE", 444: "SUL", 445: "NORTE", 446: "SUL", 447: "NORTE",
    449: "NORTE", 451: "NORTE", 452: "OESTE", 455: "NORTE", 458: "NORTE", 460: "NORTE",
    461: "OESTE", 463: "SUL", 465: "SUL", 466: "SUL", 467: "CENTRAL", 468: "CENTRAL",
    490: "CENTRAL", 491: "NORTE", 497: "CENTRAL", 498: "CENTRAL", 499: "NORTE",
}
REGIONAL_SEM = "NÃO CLASSIFICADA"


def cidades_das_os(df):
    """Cidade de cada OS, pela 'Zona Ligacao' (ZONA_CIDADE). Sem zona/cidade = vazio."""
    if "Zona Ligacao" not in df.columns:
        return pd.Series("", index=df.index)
    zonas = pd.to_numeric(df["Zona Ligacao"], errors="coerce")
    return zonas.map(lambda z: ZONA_CIDADE.get(int(z), "") if pd.notna(z) else "")


def regionais_das_os(df):
    """Regional de cada OS, pela 'Zona Ligacao' (ZONA_REGIONAL)."""
    if "Zona Ligacao" not in df.columns:
        return pd.Series(REGIONAL_SEM, index=df.index)
    zonas = pd.to_numeric(df["Zona Ligacao"], errors="coerce")
    return zonas.map(lambda z: ZONA_REGIONAL.get(int(z), REGIONAL_SEM) if pd.notna(z) else REGIONAL_SEM)


def mascara_regionais(df, regionais):
    """True nas OS das regionais escolhidas (lista vazia = todas)."""
    if not regionais:
        return pd.Series(True, index=df.index)
    return regionais_das_os(df).isin(regionais)


def mascara_cidades(df, cidades):
    """True nas OS das cidades escolhidas (lista vazia = todas)."""
    if not cidades:
        return pd.Series(True, index=df.index)
    return cidades_das_os(df).isin(cidades)


def limpar_dia_clicado():
    """Esquece o dia clicado no grafico do Tramite."""
    for k in ("dia_tramite_sel", "dia_tramite_chave", "dia_tramite_assin"):
        st.session_state.pop(k, None)


def guardar_dia_clicado(chave, datas, assinatura):
    """Callback do clique no grafico do Tramite.

    Guarda o dia clicado em session_state, para ele continuar filtrando a tela
    quando outro filtro redesenha o grafico (ex.: clique numa barra de
    'Distribuicao por Tipo de Servico'). Clicar de novo no mesmo dia limpa.
    """
    ev = st.session_state.get(chave)
    try:
        pontos = ev["selection"]["points"]
    except (KeyError, TypeError):
        pontos = getattr(getattr(ev, "selection", None), "points", None) or []
    if pontos:
        try:
            pos = int(round(float(pontos[0].get("x"))))  # posicao do dia no eixo
        except (TypeError, ValueError):
            return
        if not 0 <= pos < len(datas):
            return
        dia = datas[pos]
        if (st.session_state.get("dia_tramite_sel") == dia
                and st.session_state.get("dia_tramite_chave") == chave):
            limpar_dia_clicado()
        else:
            st.session_state["dia_tramite_sel"] = dia
            st.session_state["dia_tramite_chave"] = chave
            st.session_state["dia_tramite_assin"] = assinatura
    elif st.session_state.get("dia_tramite_assin") == assinatura:
        # Desmarcou o dia no mesmo grafico. (Se o grafico mudou por outro
        # filtro, a selecao some sozinha, mas o dia continua guardado.)
        limpar_dia_clicado()


def limpar_filtros():
    """Botao 'Limpar filtros' da sidebar: volta colaborador, tipo, cidade e o
    dia clicado no grafico do Tramite para o padrao (tudo)."""
    st.session_state["colab_select"] = "Todos"
    st.session_state["tipo_multiselect"] = []
    st.session_state["cidade_multiselect"] = []
    st.session_state["regional_multiselect"] = []
    st.session_state["mapa_resp_foco"] = None  # nome clicado no Mapa de Cobertura
    limpar_dia_clicado()
    for chave in [k for k in st.session_state.keys() if str(k).startswith("chart_tramite_")]:
        del st.session_state[chave]


# Filtros da tela (colaborador, tipo, cidade, regional, mapa, dias dos paineis
# e da auditoria). O Sair apaga todos; os widgets voltam ao padrao.
_CHAVES_FILTROS = (
    "colab_select", "_colab_click_pending", "tipo_multiselect", "cidade_multiselect",
    "regional_multiselect", "mapa_resp_foco", "vg_dias",
    "enc_data_sel", "tempos_dia_hora", "tempos_colab", "filter_audit_action", "filter_audit_colab",
)


def sair_relatorio():
    """Botao 'Sair' da faixa: fecha o relatorio desta pessoa e volta para a
    tela inicial, onde ela envia a extracao nova. Apaga o relatorio salvo e
    tira o codigo do endereco: recarregar a pagina nao traz o antigo de volta."""
    cod = _codigo_relatorio()
    if cod:
        for caminho in (os.path.join(RELATORIOS_DIR, f"{cod}.pkl"), _arquivo_encerradas(cod)):
            try:
                os.remove(caminho)
            except OSError:
                pass
    if "r" in st.query_params:
        del st.query_params["r"]
    for k in _CHAVES_RELATORIO:
        st.session_state[k] = None
    # Tira tambem todos os filtros: o proximo relatorio abre do zero
    for k in _CHAVES_FILTROS:
        st.session_state.pop(k, None)
    limpar_dia_clicado()
    for chave in [k for k in st.session_state.keys() if str(k).startswith("chart_tramite_")]:
        del st.session_state[chave]
    st.session_state.pop("_carregando_desde", None)
    liberar_memoria(forcar=True)


def filtrar_tipo_pelo_grafico(tipo):
    """Clique numa barra de 'Distribuicao por Tipo de Servico': filtra so esse
    tipo na sidebar. Se o filtro ja era so esse tipo, limpa (volta a 'Todos')."""
    atual = st.session_state.get("tipo_multiselect", [])
    st.session_state["tipo_multiselect"] = [] if atual == [tipo] else [tipo]


# ---------------------------------------------------------------------------
# Tela de carregamento (entre a tela inicial e a distribuicao)
# ---------------------------------------------------------------------------
TEMPO_MIN_CARREGANDO = 1.2  # segundos minimos na tela, para nao so "piscar"


def mostrar_tela_carregando(espaco):
    """Cobre a tela com o aviso de carregamento. Devolve o espaco reservado,
    para a tela ser removida com .empty() quando a distribuicao terminar."""
    espaco.markdown(
        """
        <style>
        .hub-carregando {
            position: fixed;
            inset: 0;
            z-index: 999995;
            display: flex;
            align-items: center;
            justify-content: center;
            background: rgba(238, 244, 253, 0.85);
            backdrop-filter: blur(10px);
            -webkit-backdrop-filter: blur(10px);
            /* seguranca: se algo der erro, a tela some sozinha e mostra o erro */
            animation: hubCarregandoSome 0.4s ease 25s forwards;
        }
        .hub-carregando__card {
            text-align: center;
            padding: 36px 48px;
            border-radius: 24px;
            background: #FFFFFF;
            border: 1px solid rgba(22, 32, 63, 0.14);
            box-shadow: 0 18px 40px rgba(22, 32, 63, 0.117);
        }
        .hub-carregando__anel {
            width: 54px;
            height: 54px;
            margin: 0 auto 20px auto;
            border-radius: 50%;
            border: 4px solid rgba(53, 185, 166, 0.18);
            border-top-color: #35B9A6;
            animation: hubCarregandoGira 0.9s linear infinite;
        }
        .hub-carregando__titulo {
            color: #16203F;
            font-size: 20px;
            font-weight: 700;
            margin: 0 0 6px 0;
        }
        .hub-carregando__texto {
            color: rgba(22, 32, 63, 0.65);
            font-size: 14px;
            margin: 0;
        }
        @keyframes hubCarregandoGira { to { transform: rotate(360deg); } }
        @keyframes hubCarregandoSome { to { opacity: 0; visibility: hidden; } }
        </style>
        <div class="hub-carregando"><div class="hub-carregando__card">
            <div class="hub-carregando__anel"></div>
            <p class="hub-carregando__titulo">Carregando relatório</p>
            <p class="hub-carregando__texto">Distribuindo as ordens de serviço...</p>
        </div></div>
        """,
        unsafe_allow_html=True,
    )
    return espaco


# ---------------------------------------------------------------------------
# Leitura da extracao do SCAE
# ---------------------------------------------------------------------------
def carregar_extracao(uploaded_file):
    """Le a extracao do SCAE e guarda no estado da sessao.

    Usada pelo upload da tela inicial e pelo da sidebar.
    """
    # O upload da sidebar continua com o arquivo depois de carregado e passa por
    # aqui a cada clique. Reler o Excel toda vez gastava ~2 s de CPU e um pico de
    # memoria por clique, por pessoa (principal causa de o app cair): o mesmo
    # arquivo so e lido uma vez.
    id_arquivo = getattr(uploaded_file, "file_id", None) or (
        getattr(uploaded_file, "name", ""), getattr(uploaded_file, "size", 0))
    if (st.session_state.get("relatorio_id") == id_arquivo
            and st.session_state.df_loaded is not None):
        if st.session_state.get("relatorio_msg"):
            st.success(st.session_state["relatorio_msg"])
        return
    try:
        df_raw = pd.read_excel(uploaded_file)
        # So as abertas seguem para o sistema; as encerradas ficam
        # separadas e so o painel admin usa.
        df, df_enc, col_enc = separar_abertas_encerradas(df_raw)
        # Repasse/Verificacao/Vistoria so entram depois de executadas em campo
        df, qtd_sem_ocorrencia, tem_col_ocorrencia = ocultar_sem_ocorrencia(df)
        # Tipos fora do HOP (ex.: Comunicado Alto Consumo): ninguem faz
        df = df[~codigos_roteamento(df).isin(CODIGOS_FORA_DO_HOP)]
        if df_enc is not None and not df_enc.empty:
            df_enc = df_enc[~codigos_roteamento(df_enc).isin(CODIGOS_FORA_DO_HOP)]
        df["Data Tramite"] = pd.to_datetime(df["Data Tramite"], errors="coerce")
        df["Data Pedido"] = pd.to_datetime(df["Data Pedido"], errors="coerce")
        df = aplicar_status(df)
        primeira_carga = st.session_state.df_loaded is None
        st.session_state.df_loaded = df
        # Hora em que ESTE arquivo foi carregado (para detectar OS que voltou). O
        # upload da sidebar passa por aqui a cada clique, entao so atualiza a hora
        # quando o arquivo e outro.
        if st.session_state.get("relatorio_id") != id_arquivo:
            st.session_state["relatorio_id"] = id_arquivo
            st.session_state["relatorio_carregado_em"] = _agora_txt()
        st.session_state.df_encerradas = df_enc
        st.session_state.col_encerramento = col_enc
        msg = f"{len(df)} registros em aberto"
        if qtd_sem_ocorrencia:
            msg += f" · {qtd_sem_ocorrencia} aguardando execução em campo (ocultas)"
        if len(df_enc):
            msg += f" · {len(df_enc)} encerradas"
        st.session_state["relatorio_msg"] = msg
        # Guarda em disco: se a conexao cair, a pessoa volta com o mesmo relatorio
        salvar_relatorio_sessao()
        ajustar_encerradas()  # quem nao e admin ja solta as encerradas aqui
        del df_raw, df_enc
        liberar_memoria(forcar=True)  # devolve a memoria da leitura do Excel
        st.success(msg)
        if not tem_col_ocorrencia:
            st.warning("A coluna 'Ocorrência Encerramento' não foi exportada na extração: "
                       "as OS de " + ", ".join(TIPOS_EXIGEM_OCORRENCIA)
                       + " aparecem mesmo sem execução em campo.")
        if primeira_carga:
            # Mostra a tela de carregamento ate a distribuicao terminar
            st.session_state["_carregando_desde"] = time.time()
            st.rerun()
    except Exception as e:
        st.error(f"Erro ao carregar: {e}")


# ---------------------------------------------------------------------------
# Cabecalho com filtros (faixa azul no topo, padrao do Portal Servicos)
# ---------------------------------------------------------------------------
# A sidebar saiu: marca, admin, filtros e upload ficam todos nesta faixa.
# Sem arquivo carregado ela nao aparece: o upload fica na tela inicial.
@st.cache_resource(max_entries=1)
def _logo_reduzida(caminho, modificado_em):
    """Logo sem a borda transparente e em tamanho de tela (3x, para ficar
    nitida em qualquer monitor), pronta para entrar no HTML. Feita uma vez e
    dividida por todos: sao ~9 KB, em vez dos ~90 KB do arquivo original."""
    with Image.open(caminho) as arq:
        img = arq.convert("RGBA")
    img = img.crop(img.getchannel("A").getbbox())
    img = img.resize((round(img.width * 150 / img.height), 150), Image.LANCZOS)
    saida = BytesIO()
    img.save(saida, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(saida.getvalue()).decode()


def marca_do_topo():
    """Logo da CORSAN (logo-sidebar.png) ao lado de "Hub Operacional". Se o
    arquivo nao estiver no repositorio, volta o icone das camadas."""
    for caminho in (ICONE_FAT, os.path.join(_ASSETS, "logo-sidebar.png")):
        try:
            logo = _logo_reduzida(caminho, os.path.getmtime(caminho))
        except Exception:
            continue
        return f'<img class="hub-topo__logo" src="{logo}" alt="CORSAN">'
    return f'<span class="hub-topo__icone">{svg_icon("layers", 22)}</span>'


selected_colab = "Todos"
selected_tipos = []
selected_cidades = []
selected_regionais = []  # so o admin ve (e usa) o filtro de regional
if st.session_state.df_loaded is not None:
    df_for_types = st.session_state.get("df_loaded")
    _carregado_cab = relatorio_carregado_em()
    _quando_cab = _carregado_cab or datetime.now(BR_TZ)
    _carimbo_cab = (("Dados de " if _carregado_cab else "Atualizado em ")
                    + f"{_quando_cab.strftime('%d/%m/%Y')} às {_quando_cab.strftime('%H:%M')}")

    with st.container(key="hub-topo"):
        # Linha 1: marca a esquerda; na ponta direita o carimbo do relatorio
        _t_marca, _t_info = st.columns([5, 4], vertical_alignment="center")
        with _t_marca:
            st.markdown(
                '<div class="hub-topo__marca">'
                f'{marca_do_topo()}'
                '<div>'
                '<div class="hub-topo__titulo">Hub <span>Operacional</span></div>'
                '<div class="hub-topo__sub">Distribuição de OS · Faturamento</div>'
                '</div>'
                '</div>',
                unsafe_allow_html=True,
            )
        with _t_info:
            _admin_pilula = ('<span class="hub-topo__carimbo hub-topo__carimbo--admin">'
                             '<span class="hub-topo__ponto"></span>Admin conectado</span>'
                             if st.session_state.is_admin else "")
            st.markdown(
                f'<div class="hub-topo__direita">{_admin_pilula}'
                f'<span class="hub-topo__carimbo"><span class="hub-topo__ponto"></span>{_carimbo_cab}</span>'
                '</div>',
                unsafe_allow_html=True,
            )
        # Linha 2: painel de filtros, com o rotulo em cima de cada campo
        with st.container(key="hub-filtros"):
            # Colaborador | Tipo | Cidade | [Regional, so admin] | Limpar | Admin | Sair
            if st.session_state.is_admin:
                _f_colab, _f_tipo, _f_cidade, _f_regional, _f_limpar, _f_admin, _f_sair = st.columns(
                    [1.1, 1.3, 1.1, 1.0, 1.0, 1.0, 1.0], vertical_alignment="bottom")
            else:
                _f_regional = None
                _f_colab, _f_tipo, _f_cidade, _f_limpar, _f_admin, _f_sair = st.columns(
                    [1.5, 1.3, 1.2, 1.3, 1.3, 1.3], vertical_alignment="bottom")

            # Seletor de colaborador
            with _f_colab:
                if COLABORADORES_ZONAS:
                    colab_names = ["Todos"] + sorted(COLABORADORES_ZONAS.keys())
                    # Clique no grafico "OS por Colaborador" (painel ADM) escolhe o nome aqui.
                    # Precisa ser aplicado ANTES de instanciar o selectbox: o Streamlit nao
                    # deixa alterar a chave de um widget ja criado no mesmo run.
                    pendente = st.session_state.pop("_colab_click_pending", None)
                    if pendente in colab_names:
                        st.session_state["colab_select"] = pendente
                    st.markdown('<p class="hub-label">Colaborador</p>', unsafe_allow_html=True)
                    selected_colab = st.selectbox("Selecione seu nome", colab_names, key="colab_select",
                                                  label_visibility="collapsed")

            # Filtro por tipo de servico (multiplos; lista vazia = todos)
            with _f_tipo:
                if "Tipo de Solicitação" in df_for_types.columns:
                    base_tipos = df_for_types
                    if selected_colab == "Todos":  # Devolucao de Valores so aparece para o Clever
                        base_tipos = sem_codigos_so_do_dono(df_for_types)
                    tipos_disponiveis = sorted(base_tipos["Tipo de Solicitação"].dropna().unique().tolist())
                    # Tira da selecao o que nao existe mais na lista (ex.: a antiga opcao
                    # BACKLOG). Ajuste feito ANTES de instanciar o multiselect.
                    escolha_atual = st.session_state.get("tipo_multiselect", [])
                    validos = [t for t in escolha_atual if t in tipos_disponiveis]
                    if validos != escolha_atual:
                        st.session_state["tipo_multiselect"] = validos
                    st.markdown('<p class="hub-label">Tipo de Serviço</p>', unsafe_allow_html=True)
                    selected_tipos = st.multiselect(
                        "Tipo de Serviço", tipos_disponiveis, key="tipo_multiselect",
                        placeholder="Todos", label_visibility="collapsed",
                    )

            # Filtro por cidade (multiplas; lista vazia = todas). A cidade vem da Zona Ligacao.
            with _f_cidade:
                if "Zona Ligacao" in df_for_types.columns:
                    cidades_disponiveis = sorted(c for c in cidades_das_os(df_for_types).unique() if c)
                    st.markdown('<p class="hub-label">Cidade</p>', unsafe_allow_html=True)
                    selected_cidades = st.multiselect(
                        "Cidade", cidades_disponiveis, key="cidade_multiselect",
                        placeholder="Todas", label_visibility="collapsed",
                    )

            # Filtro por regional (so admin; varias; lista vazia = todas)
            if _f_regional is not None:
                with _f_regional:
                    # "NAO CLASSIFICADA" (zona fora da tabela) nao aparece como opcao
                    regionais_disponiveis = sorted(set(regionais_das_os(df_for_types).unique()) - {REGIONAL_SEM})
                    escolha_reg = st.session_state.get("regional_multiselect", [])
                    validas = [r for r in escolha_reg if r in regionais_disponiveis]
                    if validas != escolha_reg:
                        st.session_state["regional_multiselect"] = validas
                    st.markdown('<p class="hub-label">Regional</p>', unsafe_allow_html=True)
                    selected_regionais = st.multiselect(
                        "Regional", regionais_disponiveis, key="regional_multiselect",
                        placeholder="Todas", label_visibility="collapsed",
                    )

            # Zera todos os filtros de uma vez (fica vermelho ao passar o mouse).
            # O X e um icone, para ficar centralizado com o texto.
            with _f_limpar:
                st.button("Limpar", key="btn_limpar_filtros", on_click=limpar_filtros,
                          icon=":material/close:", use_container_width=True)

            # Login / logout do admin
            with _f_admin:
                if not st.session_state.is_admin:
                    # Abre a janela de senha no meio da tela (ver "Janela de senha do admin")
                    if st.button("Entrar como Admin", key="btn_login", use_container_width=True):
                        st.session_state["_pedir_senha"] = True
                        st.rerun()
                else:
                    if st.button("Sair do Admin", key="btn_logout", use_container_width=True):
                        st.session_state.is_admin = False
                        st.rerun()

            # Sair: fecha o relatorio e volta para a tela inicial (novo upload)
            with _f_sair:
                st.button("Sair", key="btn_sair_relatorio", on_click=sair_relatorio,
                          icon=":material/logout:", use_container_width=True)

# ---------------------------------------------------------------------------
# Janela de senha do admin (no meio da tela, com o fundo desfocado)
# ---------------------------------------------------------------------------
if st.session_state.get("_pedir_senha") and not st.session_state.is_admin:
    st.markdown(
        """
        <style>
        .hub-login-fundo {
            position: fixed;
            inset: 0;
            z-index: 999992;
            background: rgba(238, 244, 253, 0.8);
            backdrop-filter: blur(10px);
            -webkit-backdrop-filter: blur(10px);
        }
        .st-key-hub_login {
            position: fixed;
            top: 50%;
            left: 50%;
            transform: translate(-50%, -50%);
            width: min(400px, calc(100vw - 32px));
            z-index: 999993;
            padding: 32px 32px 24px 32px;
            border-radius: 24px;
            background: #FFFFFF;
            border: 1px solid rgba(22, 32, 63, 0.14);
            box-shadow: 0 18px 40px rgba(22, 32, 63, 0.15);
        }
        .hub-login__icone {
            width: 56px;
            height: 56px;
            margin: 0 auto 14px auto;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            color: #35B9A6;
            background: rgba(53, 185, 166, 0.10);
            border: 1px solid rgba(53, 185, 166, 0.45);
        }
        .hub-login__titulo {
            text-align: center;
            color: #16203F;
            font-size: 20px;
            font-weight: 700;
            margin: 0 0 4px 0;
        }
        .hub-login__texto {
            text-align: center;
            color: rgba(22, 32, 63, 0.65);
            font-size: 14px;
            margin: 0 0 6px 0;
        }
        .st-key-hub_login [data-testid="stForm"] {
            border: none;
            padding: 0;
        }
        /* Cancelar: cores fixas, nao depende do tema do Streamlit */
        .st-key-hub_login button[data-testid="stBaseButton-secondaryFormSubmit"] {
            background: #FFFFFF !important;
            color: #26317F !important;
            border: 1px solid rgba(38, 49, 127, 0.28) !important;
        }
        .st-key-hub_login button[data-testid="stBaseButton-secondaryFormSubmit"] p {
            color: #26317F !important;
            font-weight: 600;
        }
        .st-key-hub_login button[data-testid="stBaseButton-secondaryFormSubmit"]:hover {
            background: #EEF2FB !important;
            border-color: rgba(38, 49, 127, 0.5) !important;
        }
        </style>
        <div class="hub-login-fundo"></div>
        """,
        unsafe_allow_html=True,
    )
    with st.container(key="hub_login"):
        st.markdown(
            f'<div class="hub-login__icone">{svg_icon("shield", 26)}</div>'
            '<p class="hub-login__titulo">Acesso administrador</p>'
            '<p class="hub-login__texto">Digite a senha para entrar</p>',
            unsafe_allow_html=True,
        )
        with st.form("form_senha_admin", border=False):
            senha = st.text_input("Senha", type="password", key="adm_pass",
                                  placeholder="Senha", label_visibility="collapsed")
            col_cancelar, col_entrar = st.columns(2)
            cancelar = col_cancelar.form_submit_button("Cancelar", use_container_width=True)
            entrar = col_entrar.form_submit_button("Entrar", type="primary", use_container_width=True)
        if cancelar:
            st.session_state["_pedir_senha"] = False
            st.rerun()
        elif entrar:
            if senha == ADMIN_PASS:
                st.session_state.is_admin = True
                st.session_state["_pedir_senha"] = False
                st.rerun()
            else:
                st.error("Senha incorreta")

# ---------------------------------------------------------------------------
# Conteudo principal
# ---------------------------------------------------------------------------
df = st.session_state.df_loaded

if df is None:
    # Tela inicial: so o card "Nenhum arquivo carregado" com o upload do
    # relatorio (sem a logo da CORSAN no canto). Visual minimalista: o proprio
    # icone azul e o botao de upload (clicar ou arrastar o arquivo nele), linha
    # colorida no topo e os 3 passos.
    st.markdown(
        """
        <style>
        /* Fundo com mais detalhes: brilhos suaves nas cores da marca e
           pontilhado leve */
        .stApp:has(.st-key-hub_inicio) {
            background:
                radial-gradient(circle at 10% 14%, rgba(42, 212, 201, 0.20), transparent 30%),
                radial-gradient(circle at 92% 88%, rgba(247, 148, 29, 0.16), transparent 30%),
                radial-gradient(circle at 86% 8%, rgba(38, 49, 127, 0.14), transparent 34%),
                radial-gradient(circle at 18% 92%, rgba(91, 140, 255, 0.12), transparent 30%),
                linear-gradient(180deg, #E9F1FC 0%, #F5F9FF 100%) fixed;
        }
        .stApp:has(.st-key-hub_inicio)::before {
            content: "";
            position: fixed;
            inset: 0;
            pointer-events: none;
            background-image: radial-gradient(rgba(38, 49, 127, 0.13) 1px, transparent 1.4px);
            background-size: 22px 22px;
            -webkit-mask-image: radial-gradient(ellipse 70% 60% at 50% 40%, #000 20%, transparent 85%);
            mask-image: radial-gradient(ellipse 70% 60% at 50% 40%, #000 20%, transparent 85%);
        }
        /* linha fina no topo da tela, nas cores da faixa azul */
        .stApp:has(.st-key-hub_inicio) [data-testid="stHeader"] {
            background: transparent;
            border-top: 3px solid #26317F;
        }

        .st-key-hub_inicio {
            position: relative;
            overflow: hidden;
            max-width: 500px;
            margin: 10vh auto 0 auto;
            padding: 34px 40px 26px 40px;
            border-radius: 24px;
            background: rgba(255, 255, 255, 0.92);
            border: 1px solid rgba(22, 32, 63, 0.10);
            box-shadow: 0 30px 60px -34px rgba(6, 16, 74, 0.45), 0 2px 6px rgba(22, 32, 63, 0.04);
            backdrop-filter: blur(10px);
            -webkit-backdrop-filter: blur(10px);
            animation: hubFade 0.5s ease both;
            z-index: 1;
        }
        /* linha colorida no topo do card (mesmas cores da faixa azul) */
        .st-key-hub_inicio::before {
            content: "";
            position: absolute;
            left: 0; right: 0; top: 0;
            height: 3px;
            background: linear-gradient(90deg, #26317F, #2AD4C9, #5B8CFF, #F7941D, #26317F);
            background-size: 220% 100%;
            animation: hubLinhaTopo 9s linear infinite;
        }
        .st-key-hub_inicio > div { position: relative; z-index: 1; }
        .st-key-hub_inicio [data-testid="stElementContainer"] { display: flex; justify-content: center; }
        .st-key-hub_inicio .stMarkdown, .st-key-hub_inicio [data-testid="stFileUploader"] { width: 100%; }
        .st-key-hub_inicio .hub-empty {
            background: none;
            border: none;
            box-shadow: none;
            backdrop-filter: none;
            -webkit-backdrop-filter: none;
            margin: 0;
            padding: 0;
            max-width: none;
            animation: none;
        }
        .hub-inicio__kicker-wrap { text-align: center; margin-bottom: 14px; }
        .hub-inicio__kicker {
            display: inline-block;
            padding: 4px 12px;
            border-radius: 999px;
            background: rgba(42, 212, 201, 0.12);
            color: #1E9C8F;
            font-size: 10.5px;
            font-weight: 800;
            letter-spacing: 0.18em;
            text-transform: uppercase;
        }

        /* O upload e o proprio icone: quadrado azul da faixa, seta turquesa */
        .st-key-hub_inicio [data-testid="stFileUploader"] { display: flex; justify-content: center; margin: 2px 0 2px; }
        .st-key-hub_inicio [data-testid="stFileUploader"] > section,
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"] {
            width: 68px !important;
            height: 68px !important;
            min-height: 0 !important;
            margin: 0 auto !important;
            padding: 0 !important;
            display: flex !important;
            align-items: center;
            justify-content: center;
            border-radius: 20px !important;
            border: 1px solid rgba(42, 212, 201, 0.35) !important;
            background: linear-gradient(135deg, #06104A 0%, #0B1A6B 55%, #122C8C 100%) !important;
            box-shadow: 0 16px 30px -12px rgba(6, 16, 74, 0.6), 0 0 0 8px rgba(38, 49, 127, 0.07) !important;
            cursor: pointer;
            transition: transform 0.2s ease, box-shadow 0.2s ease, border-color 0.2s ease;
        }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"]:hover {
            transform: translateY(-2px);
            border-color: #2AD4C9 !important;
            box-shadow: 0 20px 34px -12px rgba(6, 16, 74, 0.65), 0 0 0 8px rgba(42, 212, 201, 0.16) !important;
        }
        /* Arrastando o arquivo por cima: o Streamlit poe o texto "Drag and drop
           a file here" dentro do icone; o texto some e o icone cresce e brilha */
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"] > div:not([data-testid]) { display: none !important; }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"]:has(> div:not([data-testid]) > span):not(:has([data-testid="stFileChips"])) {
            transform: scale(1.12);
            border-color: #2AD4C9 !important;
            box-shadow: 0 20px 36px -12px rgba(6, 16, 74, 0.7), 0 0 0 10px rgba(42, 212, 201, 0.22) !important;
        }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"]:has(> div:not([data-testid]) > span):not(:has([data-testid="stFileChips"])) [data-testid="stIconMaterial"] {
            animation: hubSetaSobe 0.8s ease-in-out infinite alternate;
        }
        @keyframes hubSetaSobe { from { transform: translateY(2px); } to { transform: translateY(-3px); } }
        /* Arquivo recebido: o Streamlit troca o botao pelo nome do arquivo
           (escondido). No lugar, um anel turquesa girando dentro do icone e
           o halo pulsando ate a tela de carregamento abrir. */
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"] { position: relative; }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"]:has([data-testid="stFileChips"]) {
            border-color: #2AD4C9 !important;
            animation: hubHaloPulsa 1.4s ease-in-out infinite;
        }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"]:has([data-testid="stFileChips"])::after {
            content: "";
            position: absolute;
            left: 50%; top: 50%;
            width: 30px; height: 30px;
            margin: -15px 0 0 -15px;
            border-radius: 50%;
            border: 3px solid rgba(42, 212, 201, 0.22);
            border-top-color: #2AD4C9;
            animation: hubAnelGira 0.8s linear infinite;
        }
        @keyframes hubAnelGira { to { transform: rotate(360deg); } }
        @keyframes hubHaloPulsa {
            0%, 100% { box-shadow: 0 16px 30px -12px rgba(6, 16, 74, 0.6), 0 0 0 8px rgba(42, 212, 201, 0.14); }
            50% { box-shadow: 0 16px 30px -12px rgba(6, 16, 74, 0.6), 0 0 0 13px rgba(42, 212, 201, 0.24); }
        }
        .hub-inicio__dica--ok { display: none; color: #1E9C8F; }
        .st-key-hub_inicio:has([data-testid="stFileChips"]) .hub-inicio__dica--normal { display: none; }
        .st-key-hub_inicio:has([data-testid="stFileChips"]) .hub-inicio__dica--ok { display: inline; }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzoneInstructions"],
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"] button [data-testid="stMarkdownContainer"],
        .st-key-hub_inicio [data-testid="stFileUploaderFile"],
        .st-key-hub_inicio [data-testid="stFileUploaderDeleteBtn"],
        .st-key-hub_inicio [data-testid="stFileUploader"] [data-testid="stFileUploaderPagination"] { display: none !important; }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"] > span { width: 100%; height: 100%; display: flex; }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"] button {
            width: 100% !important;
            height: 100% !important;
            min-height: 0 !important;
            padding: 0 !important;
            margin: 0 !important;
            display: flex;
            align-items: center;
            justify-content: center;
            background: transparent !important;
            border: none !important;
            box-shadow: none !important;
        }
        .st-key-hub_inicio [data-testid="stFileUploaderDropzone"] button [data-testid="stIconMaterial"] {
            color: #2AD4C9 !important;
            font-size: 30px !important;
            margin: 0 !important;
        }
        .st-key-hub_inicio .hub-empty h2 { margin-top: 20px !important; }
        .hub-inicio__dica {
            margin: 6px 0 0;
            text-align: center;
            color: #8E98B5;
            font-size: 11px;
            font-weight: 600;
        }

        /* os 3 passos, bem discretos */
        .hub-inicio__passos {
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 10px;
            margin-top: 22px;
            color: #8E98B5;
            font-size: 11.5px;
            font-weight: 600;
        }
        .hub-inicio__passos span { display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
        .hub-inicio__passos b {
            width: 18px; height: 18px;
            display: inline-flex; align-items: center; justify-content: center;
            border-radius: 50%;
            background: #EEF2FB;
            color: #26317F;
            font-size: 10px;
            font-weight: 800;
        }
        .hub-inicio__passos i { width: 18px; height: 1px; background: rgba(22, 32, 63, 0.15); }
        </style>
        """,
        unsafe_allow_html=True,
    )
    with st.container(key="hub_inicio"):
        st.markdown('<div class="hub-inicio__kicker-wrap"><span class="hub-inicio__kicker">'
                    'Hub Operacional</span></div>', unsafe_allow_html=True)
        # o icone azul e o upload: clicar nele ou arrastar o arquivo em cima
        arquivo_inicio = st.file_uploader("Carregar extração", type=["xlsx", "xls"],
                                          key="file_upload_inicio", label_visibility="collapsed")
        st.markdown(
            '<div class="hub-empty">'
            '<h2>Nenhum arquivo carregado</h2>'
            '<p>Carregue a extração do SCAE.</p></div>'
            '<div class="hub-inicio__dica">'
            '<span class="hub-inicio__dica--normal">Clique no ícone ou arraste o arquivo · XLSX ou XLS</span>'
            '<span class="hub-inicio__dica--ok">Arquivo recebido · carregando…</span></div>'
            '<div class="hub-inicio__passos">'
            '<span><b>1</b>Exporte do SCAE</span><i></i>'
            '<span><b>2</b>Envie o arquivo</span><i></i>'
            '<span><b>3</b>Distribuição pronta</span></div>',
            unsafe_allow_html=True,
        )
        if arquivo_inicio is not None:
            carregar_extracao(arquivo_inicio)
    st.stop()

# ---------------------------------------------------------------------------
# Calculos principais
# ---------------------------------------------------------------------------
# Primeira carga: tela de carregamento ate o fim da pagina (removida no final)
# O espaco existe sempre, mesmo vazio: se ele so aparecesse na primeira carga, a
# pagina mudava de estrutura no clique seguinte e a aba aberta voltava para a primeira.
_espaco_carregando = st.empty()
tela_carregando = None
if "_carregando_desde" in st.session_state:
    tela_carregando = mostrar_tela_carregando(_espaco_carregando)

distribution = distribute_os(df)

# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
# (a faixa azul com a marca e os filtros e montada no topo do arquivo, em
# "Cabecalho com filtros")

is_todos = (selected_colab == "Todos")

# Dados filtrados pelo colaborador selecionado
if not is_todos and selected_colab in distribution:
    df_colab = distribution[selected_colab]
    df_view = df_colab if not df_colab.empty else df
else:
    df_colab = pd.DataFrame()
    # "Todos": sem os tipos que so o dono ve (ex.: Devolucao de Valores -> Clever)
    df_view = sem_codigos_so_do_dono(df)

# Aplicar filtro por tipo de servico (um ou mais tipos; BACKLOG = tipos do backlog)
if selected_tipos:
    df_view = df_view[mascara_tipos(df_view["Tipo de Solicitação"], selected_tipos)]
# Filtro por cidade (sidebar)
if selected_cidades:
    df_view = df_view[mascara_cidades(df_view, selected_cidades)]
# Filtro por regional (so admin)
if selected_regionais:
    df_view = df_view[mascara_regionais(df_view, selected_regionais)]

# OS executadas no HOP (Feito / Encerrado por outro) saem do grafico do Tramite
# e dos cards ate o proximo relatorio (se ainda estiverem abertas nele, voltam)
_executadas_hop = solicitacoes_executadas_hop()
if _executadas_hop and "Nº da Solicitação" in df_view.columns:
    df_aberto = df_view[~df_view["Nº da Solicitação"].map(_chave_os).isin(_executadas_hop)]
else:
    df_aberto = df_view

total_os = len(df_aberto)
os_por_dia = df_aberto.groupby(df_aberto["Data Tramite"].dt.date).size()
dia_mais_antigo = os_por_dia.index.min() if not os_por_dia.empty else date.today()
qtd_dia_antigo = os_por_dia.get(dia_mais_antigo, 0)

# ---------------------------------------------------------------------------
# Cards de metricas
# ---------------------------------------------------------------------------
# Calcular cidade mais atrasada
df_cidade_src = df_aberto
cidade_atrasada = "-"
qtd_cidade_atrasada = 0
if not df_cidade_src.empty and "Zona Ligacao" in df_cidade_src.columns and "Data Tramite" in df_cidade_src.columns:
    df_sorted = df_cidade_src.sort_values("Data Tramite", ascending=True)
    for _, row in df_sorted.iterrows():
        zona = row.get("Zona Ligacao")
        if zona and int(zona) in ZONA_CIDADE:
            cidade_atrasada = ZONA_CIDADE[int(zona)]
            break
    if cidade_atrasada != "-":
        zonas_da_cidade = [z for z, c in ZONA_CIDADE.items() if c == cidade_atrasada]
        qtd_cidade_atrasada = len(df_cidade_src[df_cidade_src["Zona Ligacao"].isin(zonas_da_cidade)])

tipos_count = df_aberto["Tipo de Solicitação"].nunique() if not df_aberto.empty else 0

# TMAX: dias entre hoje e o tramite mais antigo em aberto (ontem = TMAX 1).
# Mesma regra da medida do BI: ignora datas futuras. Usa df_view, entao
# acompanha colaborador e tipo de solicitacao.
hoje_br = datetime.now(BR_TZ).date()
tmax = None
tmax_data = None
# Devolucao de Valores (prazo de 10 dias) fica fora do TMAX do card.
if "Data Tramite" in df_aberto.columns:
    df_tmax = df_aberto[~eh_devolucao(df_aberto)] if not df_aberto.empty else df_aberto
    datas_tramite = df_tmax["Data Tramite"].dropna().dt.date
    datas_tramite = datas_tramite[datas_tramite <= hoje_br]
    if not datas_tramite.empty:
        tmax_data = datas_tramite.min()
        tmax = (hoje_br - tmax_data).days

show_cards = is_todos or (not is_todos and selected_colab in distribution and not df_colab.empty)

# Logado como admin, as abas do antigo Painel Administrativo ficam ao lado de
# Acompanhamento (sem a aba intermediaria "Painel Administrativo").
# (A aba "Mapa de Cobertura" foi retirada em 07/12/2026: o mapa pesava muito na
# memoria do Streamlit Cloud e derrubava o app.)
# Quem nao e admin so tem o Acompanhamento: sem barra de abas (um botao
# "Acompanhamento" sozinho nao serve para nada). No admin aparecem todas.
if st.session_state.is_admin:
    # O container "hub-abas" so serve para o CSS achar a barra de abas e
    # sobe-la para dentro da faixa azul, centralizada, abaixo dos filtros.
    with st.container(key="hub-abas"):
        abas = st.tabs(["Acompanhamento", "Visão Geral", "Tempos de Análise", "Cobertura de Ausencias", "Auditoria"])
    tab_acomp, tab_overview, tab_tempos, tab_absence, tab_audit = abas
else:
    tab_acomp = st.container()

# As abas ficam em cima dos cards; os cards so aparecem no Acompanhamento
with tab_acomp:
    if show_cards:
        # Os 3 mais importantes primeiro (OS's em aberto, TMAX, Dia mais
        # atrasado); Cidade e Tipos menores, a direita, do mesmo tamanho.
        col1, col2, col3, col4, col5 = st.columns([1.15, 1.15, 1.15, 1, 1])
        with col1:
            st.markdown(render_kpi(
                "clipboard", "OS's em aberto", fmt_int(total_os), "teal",
                detalhe=f"{tipos_count} tipos de serviço",
            ), unsafe_allow_html=True)
        with col2:
            # TMAX acima de 5 dias: cartao em vermelho, para chamar a atencao
            tmax_label = (f"Trâmite mais antigo: {tmax_data.strftime('%d/%m')}"
                          if tmax_data else "Sem OS em aberto")
            st.markdown(render_kpi(
                "alarm", "TMAX", str(tmax) if tmax is not None else "-", "red",
                unidade=" dias" if tmax is not None else "", detalhe=tmax_label,
                variante="alerta" if (tmax is not None and tmax > 5) else "main",
            ), unsafe_allow_html=True)
        with col3:
            dia_fmt = dia_mais_antigo.strftime("%d/%m") if dia_mais_antigo else "--"
            st.markdown(render_kpi(
                "calendar", "Dia mais atrasado", dia_fmt, "orange",
                detalhe=f"{fmt_int(qtd_dia_antigo)} OS's neste dia",
            ), unsafe_allow_html=True)
        with col4:
            if cidade_atrasada != "-":
                cidade_det = f"{fmt_int(qtd_cidade_atrasada)} OS's"
            else:
                cidade_det = ""
            st.markdown(render_kpi(
                "pin", "Cidade mais atrasada", _esc(cidade_atrasada), "navy",
                detalhe=cidade_det, variante="mini",
            ), unsafe_allow_html=True)
        with col5:
            # Igual ao cartao da Cidade: o tipo de servico com mais OS e, na
            # etiqueta, a quantidade de OS dele
            if not df_aberto.empty:
                cont_tipos = df_aberto["Tipo de Solicitação"].value_counts()
                tipo_maior = str(cont_tipos.index[0]).capitalize()
                tipo_det = f"{fmt_int(cont_tipos.iloc[0])} OS's"
            else:
                tipo_maior, tipo_det = "-", ""
            st.markdown(render_kpi(
                "layers", "Serviço mais demandado", _esc(tipo_maior), "slate",
                detalhe=tipo_det, variante="mini",
            ), unsafe_allow_html=True)
    elif not is_todos and selected_colab in distribution and df_colab.empty:
        st.info("Nenhuma OS atribuida para este colaborador.")
    elif not is_todos:
        absence = load_absence_config()
        if selected_colab in absence:
            st.warning(f"{selected_colab} esta ausente. OS's redistribuidas.")

    st.markdown("<div style='height: 20px'></div>", unsafe_allow_html=True)

with tab_acomp:
    # ---------------------------------------------------------------------------
    # Acompanhamento pelo Tramite (grafico interativo - clique no dia)
    # ---------------------------------------------------------------------------
    os_dia_df = os_por_dia.reset_index()
    os_dia_df.columns = ["Data", "Quantidade"]
    os_dia_df = os_dia_df[os_dia_df["Quantidade"] > 0]
    os_dia_df = os_dia_df.sort_values("Data")
    os_dia_df["Data_fmt"] = os_dia_df["Data"].apply(lambda d: d.strftime("%d/%m"))

    selected_dia = None

    with st.container(key="hub-panel-tramite"):
        n_dias = len(os_dia_df)
        st.markdown(panel_header(
            "Acompanhamento pelo Trâmite", "activity",
            f"{fmt_int(total_os)} OS · {n_dias} dia{'s' if n_dias != 1 else ''}",
        ), unsafe_allow_html=True)

        if not os_dia_df.empty:
            dias = os_dia_df["Data_fmt"]
            qtd = os_dia_df["Quantidade"]
            topo = float(qtd.max()) * 1.25

            chart_key = f"chart_tramite_{selected_colab}"
            piso = -topo * 0.06  # folga: a curva suavizada nao some abaixo do zero

            fig_os_dia = go.Figure()
            # Coluna invisivel por dia: clicar em qualquer altura dela seleciona o
            # dia (alvo bem maior que o ponto da linha).
            # A figura nao pode depender da selecao: se mudar a cada rerun, o
            # Streamlit zera a selecao e o filtro por dia deixa de funcionar.
            fig_os_dia.add_trace(go.Bar(
                x=list(range(len(dias))),
                y=[topo * 0.96 - piso] * len(dias),
                base=piso,
                marker=dict(color="#35B9A6", opacity=0),
                hoverinfo="none",
                showlegend=False,
            ))

            # Cor de cada dia: verde ate 5 dias; acima disso vermelho, a nao ser
            # que o dia so tenha Devolucao de Valores (prazo proprio de 10 dias):
            # ai fica laranja. Entre dois dias de cores diferentes a linha e a
            # area fazem degrade de uma cor para a outra.
            # Eixo x numerico (0, 1, 2...) com os rotulos dd/mm, para a curva
            # e o degrade poderem ser desenhados entre os dias.
            verde, vermelho, laranja = COR_ATRASO["verde"], COR_ATRASO["vermelho"], COR_ATRASO["laranja"]
            dev_view = eh_devolucao(df_aberto)
            datas_nao_dev = set(df_aberto.loc[~dev_view, "Data Tramite"].dropna().dt.date)
            idades_dia = dias_em_aberto(pd.to_datetime(os_dia_df["Data"])).tolist()
            cores_dia = [
                verde if idade <= ATRASO_LIMITE else (vermelho if dia in datas_nao_dev else laranja)
                for idade, dia in zip(idades_dia, os_dia_df["Data"])
            ]
            n_dias_graf = len(dias)

            def cor_na_posicao(x, alfa=1.0):
                """Cor da linha/area na posicao x (degrade entre os dias vizinhos)."""
                i = min(int(x), n_dias_graf - 1)
                j = min(i + 1, n_dias_graf - 1)
                return mistura_cor(cores_dia[i], cores_dia[j], x - i, alfa)

            curva_x, curva_y = curva_suave(qtd.tolist())

            # Area: degrade horizontal com a cor de cada dia (+ escurecimento embaixo)
            if n_dias_graf > 1:
                escala = [[k / (n_dias_graf - 1), mistura_cor(c, c, 0, 0.30)]
                          for k, c in enumerate(cores_dia)]
                area = dict(x=curva_x, y=curva_y, mode="lines", line=dict(width=0),
                            fill="tozeroy", hoverinfo="skip", showlegend=False)
                try:
                    fig_os_dia.add_trace(go.Scatter(**area, fillgradient=dict(
                        type="horizontal", colorscale=escala)))
                    # Escurece a base da area (mesmo efeito de antes, sumindo embaixo)
                    fig_os_dia.add_trace(go.Scatter(**area, fillgradient=dict(
                        type="vertical",
                        colorscale=[[0, "rgba(255,255,255,0.85)"], [1, "rgba(255,255,255,0)"]],
                    )))
                except ValueError:  # Plotly antigo sem fillgradient
                    fig_os_dia.add_trace(go.Scatter(**area, fillcolor="rgba(53, 185, 166, 0.14)"))

            # Linha: pedacos curtos, cada um na cor da sua posicao (degrade na virada)
            passo_linha = 3
            pedacos = []  # [cor, inicio, fim] nos pontos da curva
            for i in range(0, max(len(curva_x) - 1, 0), passo_linha):
                fim = min(i + passo_linha, len(curva_x) - 1)
                cor = cor_na_posicao((curva_x[i] + curva_x[fim]) / 2)
                if pedacos and pedacos[-1][0] == cor:
                    pedacos[-1][2] = fim
                else:
                    pedacos.append([cor, i, fim])
            for cor, ini, fim in pedacos:
                fig_os_dia.add_trace(go.Scatter(
                    x=curva_x[ini:fim + 1], y=curva_y[ini:fim + 1], mode="lines",
                    line=dict(color=cor, width=2.5), hoverinfo="skip", showlegend=False,
                ))

            # Pontos de cada dia: cor da faixa, valor em cima, tooltip e clique
            fig_os_dia.add_trace(go.Scatter(
                x=list(range(n_dias_graf)),
                y=qtd,
                customdata=dias,
                mode="markers+text",
                marker=dict(size=10, color=cores_dia,
                            line=dict(color="#FFFFFF", width=2)),
                text=qtd,
                textposition="top center",
                cliponaxis=False,
                textfont=dict(color="rgba(22, 32, 63, 0.92)", size=12),
                hovertemplate=("<b>%{customdata}</b><br>%{y} OS em aberto"
                               "<br><span style='color:#C9D3EA'>Clique para filtrar</span><extra></extra>"),
                selected=dict(marker=dict(size=15, color="#26317F")),
                unselected=dict(marker=dict(opacity=1), textfont=dict(color="rgba(22, 32, 63, 0.92)")),
                showlegend=False,
            ))

            # Dia filtrado (guardado no session_state): barrinha branca vertical
            # e ponto branco, desenhados pelo proprio grafico. A selecao do
            # Plotly some quando outro filtro redesenha o grafico; isto nao.
            dia_marcado = (st.session_state.get("dia_tramite_sel")
                           if st.session_state.get("dia_tramite_chave") == chart_key else None)
            pos_marcado = next((k for k, d in enumerate(os_dia_df["Data"]) if d == dia_marcado), None)
            if pos_marcado is not None:
                fig_os_dia.add_shape(
                    type="line", x0=pos_marcado, x1=pos_marcado, y0=0, y1=1, yref="paper",
                    line=dict(color="rgba(22, 32, 63, 0.85)", width=2), layer="below",
                )
                fig_os_dia.add_trace(go.Scatter(
                    x=[pos_marcado], y=[qtd.iloc[pos_marcado]], mode="markers",
                    marker=dict(size=15, color="#26317F", line=dict(color="#FFFFFF", width=3)),
                    hoverinfo="skip", showlegend=False,
                ))

            estilo_grafico(
                fig_os_dia,
                margin=dict(l=0, r=0, t=16, b=0),
                height=320,
                hovermode="x",
                bargap=0.18,
                xaxis=dict(
                    tickmode="array",
                    tickvals=list(range(len(dias))),
                    ticktext=dias.tolist(),
                    range=[-0.5, len(dias) - 0.5],
                    color="rgba(22, 32, 63, 0.55)",
                    # Cor fixa: nao depende do tema do Streamlit (no tema
                    # escuro as datas ficavam claras e sumiam no cartao branco)
                    tickfont=dict(size=12, color="#55618A"),
                    showgrid=False,
                    showline=False,
                    showspikes=True,
                    spikemode="across",
                    spikesnap="data",
                    spikethickness=2.5,
                    spikedash="solid",
                    spikecolor="rgba(18, 44, 140, 0.75)",
                ),
                yaxis=dict(
                    range=[piso, topo],
                    showticklabels=False,
                    showgrid=True,
                    gridcolor="rgba(22, 32, 63, 0.06)",
                    griddash="dot",
                    zeroline=False,
                ),
            )

            # O dia clicado fica guardado no session_state (callback), e nao so
            # na selecao do grafico: assim ele continua valendo quando outro
            # filtro (ex.: clique num tipo de servico) redesenha o grafico.
            datas_graf = list(os_dia_df["Data"])
            # A assinatura inclui o dia marcado: quando a barrinha aparece, o
            # grafico muda e a selecao vazia que vem disso nao apaga o dia.
            assinatura = (tuple(datas_graf), tuple(int(q) for q in qtd), dia_marcado)
            st.plotly_chart(
                fig_os_dia,
                use_container_width=True,
                config={"displayModeBar": False},
                on_select=lambda: guardar_dia_clicado(chart_key, datas_graf, assinatura),
                key=chart_key,
            )

            st.markdown(legenda_atraso(com_devolucao=laranja in cores_dia), unsafe_allow_html=True)

        # Dia guardado vale so para o grafico do mesmo colaborador
        if st.session_state.get("dia_tramite_chave") == f"chart_tramite_{selected_colab}":
            selected_dia = st.session_state.get("dia_tramite_sel")

    # ---------------------------------------------------------------------------
    # Filtro por dia (aplicado nas secoes abaixo)
    # ---------------------------------------------------------------------------
    if selected_dia is not None:
        df_dia = df_view[df_view["Data Tramite"].dt.date == selected_dia]
        dia_label = selected_dia.strftime("%d/%m/%Y")
        st.markdown(
            '<span class="hub-chip hub-chip--accent"><span class="hub-chip__dot"></span>'
            f'Filtrado por: {dia_label}'
            '<span class="hub-chip__hint">&nbsp;· clique de novo no dia para limpar</span></span>',
            unsafe_allow_html=True,
        )
    else:
        df_dia = df_view

    total_filtrado = len(df_dia)

    # ---------------------------------------------------------------------------
    # Quantidade por tipo de servico - barras horizontais (laranja)
    # ---------------------------------------------------------------------------
    titulo_tipo = "Distribuição por Tipo de Serviço"
    if selected_dia is not None:
        titulo_tipo += " — " + selected_dia.strftime("%d/%m/%Y")

    tipo_counts = df_dia["Tipo de Solicitação"].value_counts()
    # OS na faixa vermelha (acima do limite) por tipo, para a marquinha na barra.
    # Devolucao de Valores nao entra: no lugar ela mostra o TMAX proprio (prazo 10 dias).
    dev_dia = eh_devolucao(df_dia)
    vermelhas_tipo = (df_dia.loc[(dias_em_aberto(df_dia["Data Tramite"]) > ATRASO_LIMITE) & ~dev_dia,
                                 "Tipo de Solicitação"].value_counts())
    tmax_devolucao = {}  # tipo -> dias da OS de Devolucao mais antiga
    if dev_dia.any():
        idades_dev = dias_em_aberto(df_dia.loc[dev_dia, "Data Tramite"])
        tmax_devolucao = idades_dev.groupby(df_dia.loc[dev_dia, "Tipo de Solicitação"]).max().to_dict()

    def marca_tipo(tipo):
        """Numero antes da quantidade: atrasadas (vermelho) ou TMAX da Devolucao."""
        if tipo in tmax_devolucao and pd.notna(tmax_devolucao[tipo]):
            t = int(tmax_devolucao[tipo])
            cor = COR_ATRASO["vermelho"] if t > PRAZO_DEVOLUCAO else COR_ATRASO["laranja"]
            return (f'<span title="Devolução de Valores: prazo de {PRAZO_DEVOLUCAO} dias. '
                    f'TMAX = dias em aberto da OS mais antiga" '
                    f'style="color:{cor};font-weight:700;margin-right:10px">'
                    f'TMAX {t} <span style="opacity:0.7;font-weight:500">/ prazo {PRAZO_DEVOLUCAO} dias</span></span>')
        qtd_verm = vermelhas_tipo.get(tipo, 0)
        if not qtd_verm:
            return ""
        return (f'<span title="OS com mais de {ATRASO_LIMITE} dias em aberto" '
                f'style="color:{COR_ATRASO["vermelho"]};font-weight:700;margin-right:10px">'
                f'{fmt_int(qtd_verm)}</span>')
    max_count = tipo_counts.max() if not tipo_counts.empty else 1

    with st.container(key="hub-panel-tipos"):
        n_tipos = len(tipo_counts)
        st.markdown(panel_header(
            titulo_tipo, "layers",
            f"{n_tipos} tipo{'s' if n_tipos != 1 else ''} · clique para filtrar",
        ), unsafe_allow_html=True)

        if tipo_counts.empty:
            st.caption("Nenhuma OS para esta data.")
        else:
            # Cada barra e clicavel: um botao invisivel por cima dela aplica o
            # tipo no filtro "Tipo de Servico" da sidebar (clicar de novo limpa).
            st.markdown(
                """
                <style>
                [class*="st-key-hub_tipo_bar_"] {
                    position: relative;
                    gap: 0;
                }
                [class*="st-key-hub_tipo_bar_"] [data-testid="stElementContainer"]:has([data-testid="stButton"]) {
                    position: absolute;
                    inset: 0;
                    width: 100% !important;
                    height: 100% !important;
                    z-index: 2;
                }
                [class*="st-key-hub_tipo_bar_"] [data-testid="stButton"],
                [class*="st-key-hub_tipo_bar_"] [data-testid="stButton"] > div {
                    width: 100% !important;
                    height: 100% !important;
                }
                [class*="st-key-hub_tipo_bar_"] [data-testid="stButton"] button {
                    width: 100% !important;
                    height: 100% !important;
                    min-height: 0 !important;
                    padding: 0 !important;
                    display: block !important;
                    opacity: 0;
                    cursor: pointer;
                }
                [class*="st-key-hub_tipo_bar_"]:hover .hub-bar {
                    filter: brightness(1.15);
                }
                [class*="st-key-hub_tipo_bar_"]:hover .hub-bar__name {
                    color: #16203F;
                }
                </style>
                """,
                unsafe_allow_html=True,
            )
            for i, (tipo, count) in enumerate(tipo_counts.items()):
                pct = (count / total_filtrado) * 100 if total_filtrado > 0 else 0
                bar_width = (count / max_count) * 100
                with st.container(key=f"hub_tipo_bar_{i}"):
                    st.markdown(
                        f'<div class="hub-bars"><div class="hub-bar" style="--i:{i}">'
                        '<div class="hub-bar__row">'
                        f'<span class="hub-bar__name">{_esc(str(tipo))}</span>'
                        '<span class="hub-bar__val">'
                        + marca_tipo(tipo)
                        + f'{fmt_int(count)}<em>{pct:.1f}%</em></span>'
                        '</div>'
                        f'<div class="hub-bar__track"><div class="hub-bar__fill" style="width:{bar_width:.2f}%"></div></div>'
                        '</div></div>',
                        unsafe_allow_html=True,
                    )
                    st.button(f"Filtrar {tipo}", key=f"btn_tipo_bar_{i}",
                              on_click=filtrar_tipo_pelo_grafico, args=(tipo,))
            if len(vermelhas_tipo):
                st.markdown(
                    '<div style="font-size:12px;color:rgba(22, 32, 63, 0.62);margin-top:6px">'
                    f'<span style="color:{COR_ATRASO["vermelho"]};font-weight:700">Número em vermelho</span>: '
                    f'quantas OS daquele tipo estão com mais de {ATRASO_LIMITE} dias em aberto (já incluídas no total)</div>',
                    unsafe_allow_html=True,
                )

    # ---------------------------------------------------------------------------
    # Tabela e Download (colaborador selecionado OU dia selecionado)
    # ---------------------------------------------------------------------------
    # Admin conectado ve a tabela e exporta sempre, mesmo com "Todos"
    show_table = (not is_todos or selected_dia is not None
                  or st.session_state.is_admin) and not df_dia.empty

    if show_table:
        with st.container(key="hub-panel-detalhe"):
            titulo_tabela = "Detalhamento"
            if not is_todos:
                titulo_tabela += " — " + selected_colab.split("(")[0].strip()
            if selected_dia is not None:
                titulo_tabela += " — " + selected_dia.strftime("%d/%m/%Y")

            available_cols = colunas_visiveis(df_dia)
            df_display = df_dia[available_cols].copy()
            # Coluna "Dias em aberto" logo depois da Data Tramite, colorida pela faixa
            if "Data Tramite" in df_display.columns:
                df_display.insert(df_display.columns.get_loc("Data Tramite") + 1, "Dias em aberto",
                                  dias_em_aberto(df_display["Data Tramite"]).astype("Int64"))
            df_display = df_display.sort_values("Data Tramite", ascending=True)

            st.markdown(panel_header(
                titulo_tabela, "table", f"{fmt_int(len(df_display))} OS",
            ), unsafe_allow_html=True)

            if not is_todos:
                fila_de_analise(df_dia, selected_colab)
            else:
                for col in ["Data Tramite", "Data Pedido"]:
                    if col in df_display.columns:
                        df_display[col] = df_display[col].dt.strftime("%d/%m/%Y %H:%M")

                tabela = df_display
                if "Dias em aberto" in df_display.columns:
                    # Devolucao de Valores: cor pelo prazo de 10 dias; os demais, 5 dias
                    limites = pd.Series(ATRASO_LIMITE, index=df_dia.index)
                    limites[eh_devolucao(df_dia)] = PRAZO_DEVOLUCAO
                    tabela = df_display.style.apply(
                        lambda col: [estilo_celula_atraso(v, limites.get(i, ATRASO_LIMITE))
                                     for i, v in col.items()],
                        subset=["Dias em aberto"],
                    )
                st.dataframe(
                    tabela,
                    use_container_width=True,
                    height=min(38 + 4 * 35, 38 + len(df_display) * 35),
                    hide_index=True,
                )

            # Excel so com o que esta em aberto: tira as OS que o colaborador ja
            # marcou como Feito (mesmo formato e colunas de antes)
            df_excel = df_dia
            if not is_todos:
                feitas_excel = solicitacoes_feitas(selected_colab)
                if feitas_excel:
                    df_excel = df_dia[~df_dia["Nº da Solicitação"].map(_chave_os).isin(feitas_excel)]
            excel_data = dados_download(lambda d=df_excel: to_excel_download(d))
            label_parts = ["Baixar Excel"]
            if not is_todos:
                label_parts.append(selected_colab.split("(")[0].strip())
            if selected_dia is not None:
                label_parts.append(selected_dia.strftime("%d/%m"))
            download_label = " - ".join(label_parts)

            fname_parts = ["OS"]
            if not is_todos:
                fname_parts.append(selected_colab.replace(" ", "_"))
            if selected_dia is not None:
                fname_parts.append(selected_dia.strftime("%Y%m%d"))
            fname_parts.append(datetime.now(BR_TZ).strftime("%H%M"))
            download_fname = "_".join(fname_parts) + ".xlsx"

            downloaded = st.download_button(
                label=download_label,
                data=excel_data,
                file_name=download_fname,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"btn_download_{hash(str(selected_colab) + str(selected_dia)) % 99999}",
                use_container_width=True,
            )
            if downloaded and not is_todos:
                add_audit_entry(selected_colab, "download")


# ---------------------------------------------------------------------------
# Base geral do painel admin: respeita tipo, cidade e dia, mas nao o colaborador
# ---------------------------------------------------------------------------
df_mapa = sem_codigos_so_do_dono(df)  # mapa geral: sem os tipos que so o dono ve
if selected_tipos:
    df_mapa = df_mapa[mascara_tipos(df_mapa["Tipo de Solicitação"], selected_tipos)]
if selected_cidades:
    df_mapa = df_mapa[mascara_cidades(df_mapa, selected_cidades)]
if selected_regionais:
    df_mapa = df_mapa[mascara_regionais(df_mapa, selected_regionais)]
if selected_dia is not None:
    df_mapa = df_mapa[df_mapa["Data Tramite"].dt.date == selected_dia]

# ===========================================================================
# PAINEL ADMINISTRATIVO
# ===========================================================================
if st.session_state.is_admin:

    # -----------------------------------------------------------------------
    # Tab: Visao Geral (Top cidades + Ranking colaboradores)
    # -----------------------------------------------------------------------
    with tab_overview:
        sub_pend, sub_enc = st.tabs(["Pendentes", "Encerradas"])
        with sub_pend:
            _periodo_vg_css()
            # Filtro por dia (Data Tramite), no canto da barra Pendentes/Encerradas:
            # igual ao Tipo de Servico, da para escolher mais de um dia.
            # Vazio = todos os dias. Vale so para a Pendentes.
            qtd_dias_pend = (df_mapa["Data Tramite"].dropna().dt.date.value_counts().sort_index()
                             if "Data Tramite" in df_mapa.columns else pd.Series(dtype=int))
            dias_disp = list(qtd_dias_pend.index)
            # Tira da selecao o dia que nao existe mais (ex.: outro relatorio/filtro)
            escolha_dias = st.session_state.get("vg_dias", [])
            if any(d not in dias_disp for d in escolha_dias):
                st.session_state["vg_dias"] = [d for d in escolha_dias if d in dias_disp]
            with st.container(key="vg_periodo_box"):
                dias_vg = st.multiselect(
                    "Dia (Data Trâmite)", dias_disp, key="vg_dias",
                    format_func=lambda d: f"{d.strftime('%d/%m/%Y')} ({qtd_dias_pend[d]} OS)",
                    placeholder="Todos os dias", label_visibility="collapsed",
                )
            df_dia_vg, df_mapa_vg = df_dia, df_mapa
            if dias_vg:
                df_dia_vg = df_dia[df_dia["Data Tramite"].dt.date.isin(dias_vg)]
                df_mapa_vg = df_mapa[df_mapa["Data Tramite"].dt.date.isin(dias_vg)]

            # Nota dos filtros ativos (dia + tipo + colaborador vindos do topo da tela)
            filtros_ativos = []
            if not is_todos:
                filtros_ativos.append(selected_colab.split("(")[0].strip())
            if selected_tipos:
                filtros_ativos.append(selected_tipos[0] if len(selected_tipos) == 1
                                      else f"{len(selected_tipos)} tipos de servico")
            if selected_regionais:
                filtros_ativos.append("Regional " + ", ".join(selected_regionais))
            if selected_dia is not None:
                filtros_ativos.append(selected_dia.strftime("%d/%m/%Y"))
            if dias_vg:
                filtros_ativos.append(sorted(dias_vg)[0].strftime("%d/%m/%Y") if len(dias_vg) == 1
                                      else f"{len(dias_vg)} dias")
            if filtros_ativos:
                st.markdown(
                    '<span class="hub-chip hub-chip--accent"><span class="hub-chip__dot"></span>'
                    'Filtrado por: ' + _esc(" · ".join(filtros_ativos)) + "</span>",
                    unsafe_allow_html=True,
                )

            col_chart1, col_chart2 = st.columns(2)

            with col_chart1:
                st.markdown(panel_header("Top 15 Cidades com Mais OS Pendente", "building",
                                         "Top 15", variante="card"), unsafe_allow_html=True)
                # df_dia ja carrega dia + tipo + colaborador selecionados no topo
                if "Zona Ligacao" in df_dia_vg.columns and not df_dia_vg.empty:
                    df_city = df_dia_vg.copy()
                    df_city["Cidade"] = df_city["Zona Ligacao"].map(ZONA_CIDADE)
                    city_counts = df_city["Cidade"].dropna().value_counts().head(15)
                    if not city_counts.empty:
                        # Barras no padrao do Tipo de Servico, em vermelho
                        st.markdown(barras_html(list(city_counts.items()), len(df_dia_vg),
                                                cor="#E8615F"),
                                    unsafe_allow_html=True)
                    else:
                        st.info("Sem dados de cidade disponíveis.")
                else:
                    st.info("Sem OS para os filtros selecionados.")

            with col_chart2:
                # Ranking recalculado sobre o dia + tipo selecionados (todos os colaboradores)
                dist_adm = distribute_os(df_mapa_vg)
                colab_os = {name: len(d) for name, d in dist_adm.items() if not d.empty}
                colab_os = dict(sorted(colab_os.items(), key=lambda x: x[1], reverse=True))
                values = list(colab_os.values())
                st.markdown(panel_header("OS Pendente por Colaborador", "users",
                                         f"{len(values)} colaboradores", variante="card"),
                            unsafe_allow_html=True)
                if values:
                    # Barras no padrao do Tipo de Servico (laranja); com um
                    # colaborador escolhido, so ele fica aceso
                    itens = [(n.split("(")[0].strip(), q) for n, q in colab_os.items()]
                    destaque = None if is_todos else selected_colab.split("(")[0].strip()
                    st.markdown(barras_html(itens, sum(values), destaque=destaque),
                                unsafe_allow_html=True)
                else:
                    st.info("Nenhuma OS para os filtros selecionados.")

        # -----------------------------------------------------------------------
        # Tab: Encerradas (so existe quando o relatorio traz abertas + encerradas)
        # -----------------------------------------------------------------------
        with sub_enc:
            st.markdown(panel_header("Solicitações Encerradas por Usuário", "check", variante="tab"),
                        unsafe_allow_html=True)

            df_enc = st.session_state.get("df_encerradas")
            col_enc = st.session_state.get("col_encerramento")

            if df_enc is None or df_enc.empty or col_enc is None:
                st.info("Sem dados de encerradas. Carregue o relatório com OS em aberto "
                        "e encerradas para ver este gráfico.")
            else:
                df_e = df_enc.copy()
                if selected_tipos and "Tipo de Solicitação" in df_e.columns:
                    df_e = df_e[mascara_tipos(df_e["Tipo de Solicitação"], selected_tipos)]
                if selected_cidades and "Zona Ligacao" in df_e.columns:
                    df_e = df_e[mascara_cidades(df_e, selected_cidades)]
                if selected_regionais and "Zona Ligacao" in df_e.columns:
                    df_e = df_e[mascara_regionais(df_e, selected_regionais)]

                # Considera apenas quem esta na distribuicao; usuarios divergentes
                # (de outras equipes) sao desconsiderados.
                df_e = df_e[df_e[col_enc].map(norm_login).isin(LOGINS_EQUIPE)]

                # Conta por Data Encerramento (pre-selecionado: hoje), nunca Data
                # Pedido. Regra: tem Data Encerramento no dia selecionado = encerrada.
                col_data_enc = _col_data_encerramento(df_e)
                if col_data_enc is not None:
                    df_e = df_e.assign(
                        _data_enc=pd.to_datetime(df_e[col_data_enc], errors="coerce"))
                    dia_sel = st.date_input(
                        "Data de encerramento",
                        value=datetime.now(BR_TZ).date(),
                        format="DD/MM/YYYY",
                        key="enc_data_sel",
                    )
                    df_e = df_e[df_e["_data_enc"].dt.date == dia_sel]
                else:
                    st.caption("Relatório sem coluna 'Data Encerramento'; exibindo todas as encerradas.")

                if df_e.empty:
                    st.info("Nenhuma OS encerrada para os filtros selecionados.")
                else:
                    enc_counts = df_e[col_enc].value_counts().sort_values(ascending=True)
                    st.markdown(
                        '<span class="hub-chip hub-chip--accent"><span class="hub-chip__dot"></span>'
                        f'Total de encerradas: {fmt_int(enc_counts.sum())}</span>',
                        unsafe_allow_html=True,
                    )
                    # Mesmo padrao de barras da Visao Geral, na cor original (#35B9A6)
                    itens_enc = list(enc_counts.sort_values(ascending=False).items())
                    st.markdown(barras_html(itens_enc, int(enc_counts.sum()), cor="#35B9A6"),
                                unsafe_allow_html=True)

    # -----------------------------------------------------------------------
    # Tab: Cobertura de Ausencias
    # -----------------------------------------------------------------------
    with tab_absence:
        st.markdown(panel_header("Cobertura de Ausências", "users", variante="tab"),
                    unsafe_allow_html=True)
        st.caption("Selecione o colaborador ausente e defina o redirecionamento das OS.")

        if not COLABORADORES_ZONAS:
            st.info("Configure os colaboradores primeiro.")
        else:
            absence = load_absence_config()
            all_collabs = list(COLABORADORES_ZONAS.keys())

            col_a1, col_a2 = st.columns(2)

            with col_a1:
                st.markdown("**Registrar Ausencia**")
                absent_colab = st.selectbox("Colaborador ausente", all_collabs, key="absent_select")
                redirect_mode = st.radio(
                    "Redirecionamento",
                    ["Redirecionar para colega especifico", "Distribuir para todos"],
                    key="redirect_mode",
                )

                target_colab = None
                if redirect_mode == "Redirecionar para colega especifico":
                    available = [c for c in all_collabs if c != absent_colab]
                    target_colab = st.selectbox("Redirecionar para", available, key="target_select")

                # Dias (Data Tramite) das OS do ausente que serao redistribuidas.
                # Vazio = todos os dias. Os dias nao escolhidos ficam com ele.
                # Segue o filtro Tipo de Servico da sidebar: so as OS desses
                # tipos aparecem aqui e so elas sao redistribuidas.
                do_ausente = (dono_base(df) == absent_colab) & _dos_tipos(df, selected_tipos)
                qtd_por_dia = (df.loc[do_ausente, "Data Tramite"].dropna().dt.date
                               .value_counts().sort_index())
                dias_escolhidos = st.multiselect(
                    "Dias a redistribuir (Data Trâmite)",
                    list(qtd_por_dia.index),
                    format_func=lambda d: f"{d.strftime('%d/%m/%Y')} ({qtd_por_dia[d]} OS)",
                    placeholder="Todos os dias",
                    key=f"absent_dias_{absent_colab}_{'|'.join(selected_tipos)}",
                )
                if selected_tipos:
                    st.caption("Só as OS do filtro Tipo de Serviço serão redistribuídas: "
                               + ", ".join(selected_tipos))

                if st.button("Confirmar Ausencia", key="btn_confirm_absence", use_container_width=True):
                    config = {
                        "redirect_to": target_colab if redirect_mode == "Redirecionar para colega especifico" else None,
                        "distribute_all": redirect_mode == "Distribuir para todos",
                        "dias": [d.isoformat() for d in dias_escolhidos],
                        "tipos": list(selected_tipos),
                        "registered_at": datetime.now(BR_TZ).strftime("%d/%m/%Y %H:%M:%S"),
                    }
                    absence[absent_colab] = config
                    save_absence_config(absence)
                    limpar_redistribuicao(absent_colab)  # nova ausencia: reparte do zero
                    add_audit_entry(absent_colab, f"ausencia_registrada -> {target_colab or 'todos'}")
                    st.success(f"Ausencia de {absent_colab} registrada!")
                    st.rerun()

            with col_a2:
                st.markdown("**Ausencias Ativas**")
                if absence:
                    for colab, info in absence.items():
                        dest = info.get("redirect_to", "Todos")
                        if info.get("distribute_all"):
                            dest = "Distribuido para todos"
                        registered = info.get("registered_at", "")
                        dias_cfg = sorted(info.get("dias") or [])
                        dias_txt = (", ".join(datetime.strptime(d, "%Y-%m-%d").strftime("%d/%m")
                                              for d in dias_cfg)
                                    if dias_cfg else "Todos os dias")
                        tipos_txt = _esc(", ".join(info.get("tipos") or [])) or "Todos os tipos"

                        st.markdown(f"""
                        <div style="background: rgba(232, 97, 95, 0.08); border: 1px solid rgba(232, 97, 95, 0.2);
                                    border-radius: 8px; padding: 12px; margin-bottom: 8px;">
                            <div style="color: #E8615F; font-weight: 600;">{colab}</div>
                            <div style="color: rgba(22, 32, 63, 0.5); font-size: 12px;">
                                Redirecionado para: {dest}<br>
                                Dias redistribuídos: {dias_txt}<br>
                                Tipos redistribuídos: {tipos_txt}<br>
                                Registrado em: {registered}
                            </div>
                        </div>
                        """, unsafe_allow_html=True)

                    st.markdown("")
                    remove_colab = st.selectbox("Remover ausencia de", list(absence.keys()), key="remove_abs")
                    if st.button("Remover Ausencia", key="btn_remove_absence", use_container_width=True):
                        del absence[remove_colab]
                        save_absence_config(absence)
                        limpar_redistribuicao(remove_colab)
                        add_audit_entry(remove_colab, "ausencia_removida")
                        st.success(f"Ausencia de {remove_colab} removida!")
                        st.rerun()
                else:
                    st.info("Nenhuma ausencia registrada.")

    # -----------------------------------------------------------------------
    # Tab: Auditoria
    # -----------------------------------------------------------------------
    # -----------------------------------------------------------------------
    # Tab: Tempos de Analise (botoes Abrir SCAE / Feito da fila)
    # -----------------------------------------------------------------------
    with tab_tempos:
        df_t = pd.DataFrame(load_tempos())
        # Desde quando ha dados: o horario mais antigo gravado (inicio ou fim).
        # O arquivo zera quando o app reinicia, entao isso mostra o periodo
        # que os numeros abaixo cobrem.
        chip_periodo = None
        if not df_t.empty:
            horarios_t = pd.concat([
                pd.to_datetime(df_t[c], errors="coerce") for c in ("inicio", "fim", "aguardando_desde")
                if c in df_t.columns
            ]).dropna()
            if not horarios_t.empty:
                chip_periodo = (f'Dados desde {horarios_t.min().strftime("%d/%m às %H:%M")}'
                                f' · último {horarios_t.max().strftime("%d/%m às %H:%M")}')
        st.markdown(panel_header("Tempos de Análise", "alarm", chip_periodo, variante="tab",
                                 chip_accent=True), unsafe_allow_html=True)

        if df_t.empty:
            st.caption("Tempo entre o clique em Abrir SCAE e o clique em Feito, por OS. "
                       "Os registros somem quando o app reinicia (commit ou app dormindo): "
                       "baixe o Excel no fim do dia e salve na pasta do OneDrive.")
            st.info("Nenhuma análise registrada ainda.")
        else:
            if "duracao_seg" not in df_t.columns:
                df_t["duracao_seg"] = None
            df_t["_status"] = [status_registro(r) for r in df_t.to_dict("records")]
            # Dia de cada registro: o do clique em Feito/encerramento (fim); sem fim
            # (em andamento / aguardando), o dia em que a analise comecou.
            _dia_reg = pd.to_datetime(df_t["fim"], errors="coerce") if "fim" in df_t else pd.Series(pd.NaT, index=df_t.index)
            for _c in ("aguardando_desde", "inicio"):
                if _c in df_t.columns:
                    _dia_reg = _dia_reg.fillna(pd.to_datetime(df_t[_c], errors="coerce"))
            df_t["_dia"] = _dia_reg.dt.date
            dias_t = sorted(df_t["_dia"].dropna().unique(), reverse=True)

            # Linha de cima: explicacao a esquerda, colaborador e dia a direita. Os dois
            # filtram a aba inteira (cards, grafico por hora, tabelas e registros).
            col_txt_t, col_colab_t, col_dia_t = st.columns([1.8, 1.2, 0.7], vertical_alignment="center")
            with col_txt_t:
                st.caption("Tempo entre o clique em Abrir SCAE e o clique em Feito, por OS. "
                           "Os registros somem quando o app reinicia (commit ou app dormindo): "
                           "baixe o Excel no fim do dia e salve na pasta do OneDrive.")
            dia_hora = None
            if dias_t:
                if st.session_state.get("tempos_dia_hora") not in dias_t:
                    st.session_state["tempos_dia_hora"] = dias_t[0]
                with col_dia_t:
                    dia_hora = st.selectbox(
                        "Dia", dias_t, format_func=lambda d: d.strftime("%d/%m/%Y"),
                        key="tempos_dia_hora", label_visibility="collapsed",
                    )
            df_dia_t = df_t[df_t["_dia"] == dia_hora] if dia_hora is not None else df_t
            dia_txt = dia_hora.strftime("%d/%m/%Y") if dia_hora is not None else "todos os dias"
            # Colaboradores com registro em qualquer dia: trocar o dia nao perde o nome
            opcoes_colab_t = ["Todos"] + sorted(df_t["colaborador"].dropna().unique())
            if st.session_state.get("tempos_colab") not in opcoes_colab_t:
                st.session_state["tempos_colab"] = "Todos"
            with col_colab_t:
                colab_t = st.selectbox(
                    "Colaborador", opcoes_colab_t,
                    format_func=lambda c: "Todos os colaboradores" if c == "Todos" else c,
                    key="tempos_colab", label_visibility="collapsed",
                )
            if colab_t != "Todos":
                df_dia_t = df_dia_t[df_dia_t["colaborador"] == colab_t]

            # Tempo vale so para as Feitas (inclui a 1a analise das que
            # ficaram aguardando retorno); "Encerrado por outro" nao conta tempo
            todas_feitas = df_dia_t[(df_dia_t["_status"] == "feito") & df_dia_t["duracao_seg"].notna()].copy()
            todas_feitas["duracao_seg"] = todas_feitas["duracao_seg"].astype(float)
            # Tempo suspeito: Feito com menos de 10 s (provavel Abrir SCAE clicado so
            # no fim da analise). Fica fora das medias para nao distorcer.
            suspeitas_t = todas_feitas[todas_feitas["duracao_seg"] < TEMPO_SUSPEITO_SEG]
            # Mais de 40 min: OS esquecida aberta. Conta em "OS feitas", mas fica fora
            # dos tempos para nao sujar o indicador.
            longas_t = todas_feitas[todas_feitas["duracao_seg"] > TEMPO_MAXIMO_SEG]
            feitas_t = todas_feitas[(todas_feitas["duracao_seg"] >= TEMPO_SUSPEITO_SEG)
                                    & (todas_feitas["duracao_seg"] <= TEMPO_MAXIMO_SEG)]

            # Cards no mesmo padrao do Acompanhamento
            n_andamento = int((df_dia_t["_status"] == "andamento").sum())
            n_aguardando = int((df_dia_t["_status"] == "aguardando").sum())
            n_outro = int((df_dia_t["_status"] == "outro").sum())
            # Mediana em duas partes: numero grande + unidade pequena (cabe no card)
            if len(feitas_t):
                med_txt = fmt_duracao(feitas_t["duracao_seg"].median())
                med_val, _, med_unid = med_txt.partition("min")
                med_unid = ("min" + med_unid) if med_unid or med_txt.endswith("min") else ""
                if not med_unid:  # "45s" ou "1h 05min"
                    med_val, med_unid = med_txt, ""
            else:
                med_val, med_unid = "-", ""
            k1, k2, k3, k4, k5, k6 = st.columns([1.1, 1.1, 1, 1, 1, 1])
            with k1:
                st.markdown(render_kpi(
                    "check", "OS feitas", fmt_int(len(todas_feitas)), "teal",
                    detalhe=(f"{len(longas_t)} acima de {TEMPO_MAXIMO_SEG // 60}min"
                             if len(longas_t) else f"em {dia_hora.strftime('%d/%m')}" if dia_hora else ""),
                ), unsafe_allow_html=True)
            with k2:
                st.markdown(render_kpi(
                    "alarm", "Mediana", med_val, "navy", unidade=med_unid,
                    detalhe=f"{fmt_int(len(feitas_t))} OS no cálculo",
                ), unsafe_allow_html=True)
            with k3:
                st.markdown(render_kpi(
                    "activity", "Andamento", fmt_int(n_andamento), "slate",
                    detalhe="sem Feito", variante="mini",
                ), unsafe_allow_html=True)
            with k4:
                st.markdown(render_kpi(
                    "history", "Aguardando", fmt_int(n_aguardando), "orange",
                    detalhe="retorno", variante="mini",
                ), unsafe_allow_html=True)
            with k5:
                st.markdown(render_kpi(
                    "users", "Por outro", fmt_int(n_outro), "navy",
                    detalhe="sem tempo", variante="mini",
                ), unsafe_allow_html=True)
            with k6:
                st.markdown(render_kpi(
                    "shield", "Suspeito", fmt_int(len(suspeitas_t)), "red",
                    detalhe=f"menos de {TEMPO_SUSPEITO_SEG}s", variante="mini",
                ), unsafe_allow_html=True)
            if len(suspeitas_t) or len(longas_t):
                partes = []
                if len(suspeitas_t):
                    partes.append(f"{len(suspeitas_t)} com tempo suspeito (menos de {TEMPO_SUSPEITO_SEG}s)")
                if len(longas_t):
                    partes.append(f"{len(longas_t)} com mais de {TEMPO_MAXIMO_SEG // 60} minutos")
                st.caption("Fora dos tempos: " + " e ".join(partes)
                           + ". Continuam contando em OS feitas.")

            # Quais sao as OS suspeitas: ligacao, quem fez, quando e em quanto tempo
            if len(suspeitas_t):
                with st.container(key="hub-panel-tempos-suspeitas"):
                    st.markdown(panel_header("OS suspeitas", "shield",
                                             f"{fmt_int(len(suspeitas_t))} OS · {dia_txt}"),
                                unsafe_allow_html=True)
                    st.markdown(suspeitas_html(suspeitas_t.sort_values("fim", ascending=False)),
                                unsafe_allow_html=True)

            # OS encerradas por hora (08:00 as 18:00): Feito + Encerrado por outro,
            # pela hora do clique (fim), no dia escolhido acima.
            enc_t = df_dia_t[df_dia_t["_status"].isin(["feito", "outro"])].copy()
            enc_t["_fim"] = pd.to_datetime(enc_t["fim"], errors="coerce") if "fim" in enc_t else pd.NaT
            do_dia = enc_t.dropna(subset=["_fim"])
            horas = list(range(8, 18))  # 08:00-09:00 ... 17:00-18:00
            por_hora = do_dia["_fim"].dt.hour.value_counts()
            qtd_h = [int(por_hora.get(h, 0)) for h in horas]
            with st.container(key="hub-panel-tempos-hora"):
                st.markdown(panel_header("OS encerradas por hora", "activity",
                                         f"{fmt_int(sum(qtd_h))} OS · {dia_txt}"),
                            unsafe_allow_html=True)
                if do_dia.empty:
                    st.info("Nenhuma OS encerrada neste dia.")
                else:
                    feitas_h = do_dia[do_dia["_status"] == "feito"]["_fim"].dt.hour.value_counts()
                    outro_h = do_dia[do_dia["_status"] == "outro"]["_fim"].dt.hour.value_counts()
                    fig_h = go.Figure(go.Bar(
                        x=[f"{h:02d}:00" for h in horas],
                        y=qtd_h,
                        text=[q if q else "" for q in qtd_h],
                        textposition="outside",
                        textfont=dict(color="#16203F", size=12),
                        marker=dict(color="#35B9A6", cornerradius=6),
                        customdata=[[f"{h:02d}:00", f"{h + 1:02d}:00", int(feitas_h.get(h, 0)),
                                     int(outro_h.get(h, 0))] for h in horas],
                        hovertemplate=("<b>%{customdata[0]} às %{customdata[1]}</b><br>"
                                       "%{y} OS encerradas<br>Feito: %{customdata[2]}"
                                       " · Encerrado por outro: %{customdata[3]}<extra></extra>"),
                    ))
                    estilo_grafico(
                        fig_h,
                        margin=dict(l=0, r=0, t=24, b=0),
                        height=260,
                        bargap=0.25,
                        xaxis=dict(color="rgba(22, 32, 63, 0.55)", showgrid=False, showline=False,
                                   fixedrange=True,
                                   # Cor fixa: nao depende do tema do Streamlit
                                   tickfont=dict(size=12, color="#55618A")),
                        yaxis=dict(showticklabels=False, showgrid=True, zeroline=False,
                                   gridcolor="rgba(22, 32, 63, 0.06)", griddash="dot",
                                   range=[0, max(qtd_h + [1]) * 1.25], fixedrange=True),
                    )
                    st.plotly_chart(fig_h, use_container_width=True, config={"displayModeBar": False},
                                    key="graf_tempos_hora")
                    fora = len(do_dia) - sum(qtd_h)
                    if fora:
                        st.caption(f"{fora} OS encerradas fora do horário de 08:00 às 18:00.")

            # Tempo por tipo e por colaborador (mediana fica so no card de cima)
            def _resumo(col):
                g = feitas_t.groupby(col)["duracao_seg"]
                r = pd.DataFrame({"OS": g.size(), "medio": g.mean(),
                                  "min": g.min(), "max": g.max()})
                return r.sort_values("OS", ascending=False).reset_index()

            for campo, titulo, icone, rotulo, nome_col in (
                ("tipo", "Por tipo de solicitação", "layers", "tipos", "Tipo de Solicitação"),
                ("colaborador", "Por colaborador", "users", "colaboradores", "Colaborador"),
            ):
                res = _resumo(campo) if len(feitas_t) else pd.DataFrame()
                with st.container(key=f"hub-panel-tempos-{campo}"):
                    st.markdown(panel_header(titulo, icone, f"{len(res)} {rotulo} · {dia_txt}"),
                                unsafe_allow_html=True)
                    if res.empty:
                        st.info("Nenhuma OS feita com tempo válido neste dia.")
                    else:
                        st.markdown(tabela_tempos_html(res, campo, nome_col), unsafe_allow_html=True)

            # Registros do dia (o Excel baixa todos os dias: e o backup)
            nomes_status = {"andamento": "Em andamento", "aguardando": "Aguardando retorno",
                            "feito": "Feito", "outro": "Encerrado por outro colaborador"}

            def _montar_registros(base):
                reg = base.assign(Status=base["_status"].map(nomes_status)).drop(
                    columns=["_status", "_dia", "status", "aguardando_desde"], errors="ignore").rename(columns={
                    "colaborador": "Colaborador", "solicitacao": "Nº da Solicitação",
                    "ligacao": "Nº Ligação", "tipo": "Tipo de Solicitação", "cidade": "Cidade",
                    "data_tramite": "Data Trâmite", "inicio": "Início", "fim": "Fim",
                    "duracao_seg": "Duração (s)",
                })
                reg["Duração"] = reg["Duração (s)"].map(
                    lambda v: fmt_duracao(v) if pd.notna(v) else "-")
                reg["Tempo suspeito"] = [
                    "Sim" if (stt == "Feito" and pd.notna(v) and float(v) < TEMPO_SUSPEITO_SEG) else ""
                    for stt, v in zip(reg["Status"], reg["Duração (s)"])
                ]
                return reg.sort_values("Início", ascending=False, na_position="last")

            registros_t = _montar_registros(df_dia_t)
            with st.container(key="hub-panel-tempos-registros"):
                st.markdown(panel_header("Registros", "table",
                                         f"{fmt_int(len(registros_t))} registros · {dia_txt}"),
                            unsafe_allow_html=True)
                st.dataframe(registros_t, use_container_width=True, hide_index=True, height=320)

                def _excel_tempos(d=df_t):
                    buf_t = BytesIO()
                    _montar_registros(d).to_excel(buf_t, index=False)
                    return buf_t.getvalue()
                st.download_button(
                    "Baixar tempos (Excel)",
                    data=dados_download(_excel_tempos),
                    file_name=f"tempos_analise_{datetime.now(BR_TZ).strftime('%Y%m%d_%H%M')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="btn_baixar_tempos",
                    use_container_width=True,
                )

    with tab_audit:
        st.markdown(panel_header("Auditoria", "history", variante="tab"),
                    unsafe_allow_html=True)
        st.caption("Registro de todas as ações realizadas no sistema.")

        audit_log = load_audit_log()

        if audit_log:
            audit_df = pd.DataFrame(audit_log)
            audit_df = audit_df.sort_values("timestamp", ascending=False)

            # Filtros
            col_f1, col_f2 = st.columns(2)
            with col_f1:
                filter_colab = st.multiselect(
                    "Filtrar por colaborador",
                    audit_df["colaborador"].unique().tolist(),
                    key="filter_audit_colab",
                )
            with col_f2:
                filter_action = st.multiselect(
                    "Filtrar por acao",
                    audit_df["action"].unique().tolist(),
                    key="filter_audit_action",
                )

            if filter_colab:
                audit_df = audit_df[audit_df["colaborador"].isin(filter_colab)]
            if filter_action:
                audit_df = audit_df[audit_df["action"].isin(filter_action)]

            st.markdown(f"""
            <div style="margin-bottom: 12px; color: rgba(22, 32, 63, 0.5); font-size: 13px;">
                Total de registros: <strong style="color:#1E9C8F">{len(audit_df)}</strong>
            </div>
            """, unsafe_allow_html=True)

            # Um bloco so com todas as linhas (antes era um elemento por registro,
            # pesado quando o historico cresce); mesma aparencia
            linhas_audit = []
            for row in audit_df.to_dict("records"):
                action_icon = "📥" if row["action"] == "download" else "🔄"
                action_color = "#1E9C8F" if row["action"] == "download" else "#F39232"
                linhas_audit.append(
                    '<div style="background: #FFFFFF; border-radius: 8px; padding: 10px 16px;'
                    ' border: 1px solid rgba(38, 49, 127, 0.09); margin-bottom: 6px;'
                    ' display: flex; justify-content: space-between; align-items: center;"><div>'
                    f'<span style="margin-right: 8px;">{action_icon}</span>'
                    f'<span style="color: #16203F; font-weight: 500;">{_esc(str(row["colaborador"]))}</span>'
                    f'<span style="color: {action_color}; font-size: 12px; margin-left: 8px;">{_esc(str(row["action"]))}</span>'
                    f'</div><span style="color: rgba(22, 32, 63, 0.4); font-size: 12px;">{_esc(str(row["timestamp"]))}</span>'
                    '</div>')
            if linhas_audit:
                st.markdown("".join(linhas_audit), unsafe_allow_html=True)

            st.markdown("<div style='height: 10px'></div>", unsafe_allow_html=True)
            if st.button("Limpar Historico", key="btn_clear_audit"):
                save_audit_log([])
                st.success("Historico limpo!")
                st.rerun()
        else:
            st.info("Nenhum registro de auditoria ainda.")


# Fim da pagina: remove a tela de carregamento da primeira carga
if tela_carregando is not None:
    inicio_carga = st.session_state.pop("_carregando_desde", time.time())
    falta = TEMPO_MIN_CARREGANDO - (time.time() - inicio_carga)
    if falta > 0:
        time.sleep(falta)
    tela_carregando.empty()

# Fim de cada execucao: solta as tabelas desta tela e a memoria das anteriores
soltar_tela(globals())
liberar_memoria()
