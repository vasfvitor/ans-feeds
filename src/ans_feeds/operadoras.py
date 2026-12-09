"""One record per operator for the public portal: registry, complaints compared with peers, quality
score, SUS reimbursement and events. Facts with their base and source only, no score of our own.

Left out on purpose: the prudential class S1-S4 (a size and risk segment for capital rules, not a
financial health grade), PORCENTAGEM_HC (meaning not verified), and the series the ANS stopped
updating (resolution rate up to 2019-10, coverage guarantee up to 4Q2024, penalties up to 03/2025).
"""

from __future__ import annotations

import csv
import re
import statistics
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

from . import eventos as ev
from . import snapshots
from .eventos import Evento

SCHEMA = Path(__file__).with_name("dados_schema.md")
IGR = "pda-023-igr.csv"
# the year range in the name grows each year (…2016_2025.csv, then …2016_2026.csv)
IDSS = re.compile(r"^pda-020-historico-idss-\d{4}_\d{4}\.csv$")
RESSARCIMENTO = re.compile(r"^\d{6}_Indice_de_Efetivo_Pagamento\.csv$")
COBERTURAS = {
    "Assistência médica": "médico-hospitalar",
    "Exclusivamente odontológica": "odontológica",
}
SERIE_TRIMESTRES = 8
# RN 623/2024 "Excelência" target, per year: the index (complaints per month per 100,000
# beneficiaries in the quarter) must stay at or below it, or the quarter must have at most
# ATALHO_RN623 complaints, in every coverage the operator has. 2026: the text of the 2T2026 lists
# (the IDSS 2026 target of indicator 3.3 plus 20%); rebuilding that list from the IGR with it
# matches 426 of 430 operators (pesquisa/VALIDACAO.md, question 1). A year missing here gives no
# verdict: add it from the first list of the year.
META_RN623 = {2026: {"médico-hospitalar": 2.4, "odontológica": 0.6}}
ATALHO_RN623 = {"médico-hospitalar": 3, "odontológica": 2}
LISTA_RN623 = re.compile(r"Excel.*_(\dT\d{4})[_.]")
CANCELADAS_ANOS = 5
IDSS_DIMENSOES = {
    "IDQS": "qualidade da atenção à saúde",
    "IDGA": "garantia de acesso",
    "IDSM": "sustentabilidade no mercado",
    "IDGR": "gestão de processos e regulação",
}
MESES = (
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)
# the series the ANS stopped updating (`fora`): the last period is read from the stored copy
TR = "pda-048-taxa_de_resolutividade.csv"
GARANTIA = "monit_garantia_atendimento.csv"
# snapshot.sh keeps only the Last-Modified and sha256 of the penalties file (41 MB), so its last
# decision is a fact checked by hand: pesquisa/VALIDACAO.md, question 6 (DT_DECISAO_1A up to
# 2025-03-31, NR_COMPETENCIA_CARGA 202503 on every row), on the file of Last-Modified
# 05/10/2026 at this URL
PENALIDADES = {
    "url": "https://dadosabertos.ans.gov.br/FTP/PDA/penalidades_aplicadas_a_operadoras/"
    "penalidades_aplicadas_a_operadoras.csv",
    "ultima_decisao": "2025-03-31",
    "conferido_em": "2026-10-22",
}


def numero(valor: str) -> float | None:
    valor = valor.strip().rstrip("%").replace(".", "").replace(",", ".")
    try:
        return float(valor)
    except ValueError:
        return None


def trimestre(competencia: str) -> str:
    ano, mes = competencia.split("-")
    return f"{(int(mes) - 1) // 3 + 1}T{ano}"


def _ordem_tri(t: str) -> tuple[int, int]:
    return int(t[2:]), int(t[0])


def trimestres_fechados(competencias: set[str]) -> list[str]:
    """Quarters with all three months in the file, oldest first."""
    tris = sorted({trimestre(c) for c in competencias if c}, key=_ordem_tri)
    return [t for t in tris if sum(trimestre(c) == t for c in competencias if c) == 3]


def mediana(valores: list[float]) -> float | None:
    return round(statistics.median(valores), 2) if valores else None


class Reclamacoes(NamedTuple):
    por_operadora: dict[str, list[dict]]
    beneficiarios: dict[str, int]  # all coverages, in `competencia`
    competencia: str | None  # the latest month in the IGR
    # all coverages, 12 months before `competencia`: the portal reads a loss of clients from it
    beneficiarios_ano_antes: dict[str, int]


def mes_antes(competencia: str, meses: int) -> str:
    """ "2026-09", 12 → "2025-09"."""
    ano, mes = map(int, competencia.split("-"))
    n = ano * 12 + mes - 1 - meses
    return f"{n // 12}-{n % 12 + 1:02d}"


def reclamacoes(root: Path) -> Reclamacoes:
    """Quarterly complaint index (RN 623 formula: complaints per month per 100,000 beneficiaries),
    per operator and coverage, with the median of operators of the same size and coverage in the
    latest closed quarter. Also the beneficiaries in the latest month and 12 months before it."""
    path = snapshots.latest(root, IGR)
    if not path:
        return Reclamacoes({}, {}, None, {})
    meses: dict[tuple[str, str, str], list[tuple[str, int, int, str]]] = defaultdict(list)
    competencias: set[str] = set()
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter=";"):
            reg, cob = ev.registro(r["REGISTRO_OPERADORA"]), COBERTURAS.get(r["COBERTURA"])
            if not reg or not cob or not r["COMPETENCIA"]:
                continue
            competencias.add(r["COMPETENCIA"])
            meses[(reg, cob, trimestre(r["COMPETENCIA"]))].append(
                (
                    r["COMPETENCIA"],
                    int(r["QTD_RECLAMACOES"] or 0),
                    int(r["QTD_BENEFICIARIOS"] or 0),
                    r["PORTE_OPERADORA"],
                )
            )
    fechados = trimestres_fechados(competencias)
    serie_tris = fechados[-SERIE_TRIMESTRES:]
    ultimo = fechados[-1] if fechados else None

    def calc(lst):
        if len(lst) != 3:
            return None
        nips = sum(n for _, n, _, _ in lst)
        benef = sum(b for _, _, b, _ in lst) / 3
        porte = max(lst)[3]
        igr = round((nips / 3) / benef * 100000, 2) if benef else None
        return {"nips": nips, "beneficiarios_media": round(benef), "porte": porte, "igr": igr}

    por_op: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)
    for (reg, cob, tri), lst in meses.items():
        if tri in serie_tris:
            c = calc(lst)
            if c:
                por_op[(reg, cob)][tri] = c
    pares: dict[tuple[str, str], list[float]] = defaultdict(list)
    for (_, cob), tris in por_op.items():
        c = tris.get(ultimo)
        if c and c["igr"] is not None:
            pares[(cob, c["porte"])].append(c["igr"])

    out: dict[str, list[dict]] = defaultdict(list)
    for (reg, cob), tris in sorted(por_op.items()):
        c = tris.get(ultimo)
        if not c:
            continue
        grupo = pares[(cob, c["porte"])]
        out[reg].append(
            {
                "cobertura": cob,
                "trimestre": ultimo,
                "indice": c["igr"],
                "reclamacoes": c["nips"],
                "beneficiarios_media": c["beneficiarios_media"],
                "porte": c["porte"],
                "mediana_mesmo_porte": mediana(grupo),
                "operadoras_mesmo_porte": len(grupo),
                "serie": [
                    {"trimestre": t, "indice": tris[t]["igr"], "reclamacoes": tris[t]["nips"]}
                    for t in serie_tris
                    if t in tris
                ],
            }
        )
    ultima_comp = max(competencias) if competencias else None
    ano_antes = mes_antes(ultima_comp, 12) if ultima_comp else None
    beneficiarios: dict[str, int] = defaultdict(int)
    antes: dict[str, int] = defaultdict(int)
    for (reg, _, _tri), lst in meses.items():
        for comp, _, b, _ in lst:
            if comp == ultima_comp:
                beneficiarios[reg] += b
            elif comp == ano_antes:
                antes[reg] += b
    return Reclamacoes(dict(out), dict(beneficiarios), ultima_comp, dict(antes))


def listas_rn623(root: Path) -> dict[str, list[str]]:
    """Quarter -> URLs of the official Excelência lists (MH and OD PDFs) the snapshots hold."""
    out: dict[str, list[str]] = defaultdict(list)
    estado = root / "ESTADO.tsv"
    if estado.is_file():
        for line in sorted(estado.read_text(encoding="utf-8").splitlines()):
            cols = line.split("\t")
            m = LISTA_RN623.search(cols[0])
            if m and len(cols) > 1 and cols[0].lower().endswith(".pdf"):
                out[m.group(1)].append(cols[1])
    return dict(out)


def meta_rn623(reclamacoes_op: list[dict], listas: dict[str, list[str]]) -> dict | None:
    """Whether the latest closed quarter meets the RN 623 Excelência target, by our arithmetic on
    the IGR (the ANS reprocesses it every month, so a published list can differ by a few
    operators). None without complaint data or without the target of that year."""
    if not reclamacoes_op:
        return None
    tri = reclamacoes_op[0]["trimestre"]
    meta = META_RN623.get(int(tri[2:]))
    if not meta:
        return None
    atingiu = all(
        r["reclamacoes"] <= ATALHO_RN623[r["cobertura"]]
        or (r["indice"] is not None and r["indice"] <= meta[r["cobertura"]])
        for r in reclamacoes_op
    )
    coberturas = [r["cobertura"] for r in reclamacoes_op]
    return {
        "trimestre": tri,
        "atingiu": atingiu,
        "meta": {c: meta[c] for c in coberturas},
        "ate_reclamacoes": {c: ATALHO_RN623[c] for c in coberturas},
        "listas": listas.get(tri, []),
    }


def idss(root: Path) -> tuple[dict[str, dict], str | None]:
    path = snapshots.latest(root, IDSS)
    if not path:
        return {}, None
    rows = ev.rows(path)
    anos = sorted({c.split("_", 1)[1] for c in rows[0] if c.startswith("IDSS_")} if rows else set())
    if not anos:
        return {}, None
    sufixo = anos[-1]  # e.g. "2025_2024": published in 2025, base year 2024
    por_modalidade: dict[str, list[float]] = defaultdict(list)
    valores: dict[str, tuple[str, float | None, dict]] = {}
    for r in rows:
        reg = ev.registro(r["REGISTRO_OPERADORA"])
        if not reg:
            continue
        valor = numero(r[f"IDSS_{sufixo}"])
        dims = {k: numero(r.get(f"{k}_{sufixo}", "")) for k in IDSS_DIMENSOES}
        valores[reg] = (r["MODALIDADE"], valor, dims)
        if valor is not None:
            por_modalidade[r["MODALIDADE"]].append(valor)
    ano, base = sufixo.split("_")
    out = {}
    for reg, (modalidade, valor, dims) in valores.items():
        grupo = por_modalidade[modalidade]
        out[reg] = {
            "ano": int(ano),
            "ano_base": int(base),
            "valor": valor,
            "motivo": None if valor is not None else "não divulgado pela ANS",
            "dimensoes": {k: {"nome": IDSS_DIMENSOES[k], "valor": v} for k, v in dims.items()},
            "mediana_mesma_modalidade": mediana(grupo),
            "operadoras_mesma_modalidade": len(grupo),
        }
    return out, sufixo


def ressarcimento(root: Path) -> tuple[dict[str, dict], str | None]:
    path = snapshots.latest(root, RESSARCIMENTO)
    if not path:
        return {}, None
    out = {}
    for r in ev.rows(path):
        reg = ev.registro(r["CODIGO_OPERADORA"])
        if not reg:
            continue
        out[reg] = {
            "competencia": r["COMPETENCIA"],
            "indice_pagamento": numero(r["INDICE_ADIMPLENCIA"]),
            "indice_pagamento_5anos": numero(r["INDICE_ADIMPLENCIA_5ANOS"]),
            "valor_cobrado": numero(r["VALOR_COBRADO_ACUMULADO"]),
            "valor_pago": numero(r["VALOR_PAGO_ACUMULADO"]),
            # the ANS index counts this as paid: (pago + parcelado) / cobrado, checked on every row
            "valor_parcelado": numero(r["VALOR_PARCELADO_ACUMULADO"]),
        }
    return out, path.name


def _evento_curto(e: Evento) -> dict:
    return {"tipo": e.tipo, "id": e.id, "data": e.data.isoformat(), "titulo": e.titulo}


def _br(dia: str) -> str:
    return date.fromisoformat(dia).strftime("%d/%m/%Y")


class Periodo(NamedTuple):
    """The newest period of a series the pages show: a stopped series is measured against it."""

    freq: str  # "mes" or "trimestre"
    ordem: int  # months (or quarters) counted from year 0, so consecutive periods differ by 1
    frase: str  # how the sentence of a stopped series names it


def _ordem_mes(competencia: str) -> int:
    ano, mes = competencia.split("-")[:2]
    return int(ano) * 12 + int(mes) - 1


def _ordem_trimestre(tri: str) -> int:
    ano, n = _ordem_tri(tri)
    return ano * 4 + n - 1


def _mes_por_extenso(competencia: str) -> str:
    ano, mes = competencia.split("-")[:2]
    return f"{MESES[int(mes) - 1]} de {ano}"


def _trimestre_por_extenso(tri: str, com_ano: bool = True) -> str:
    ano, n = _ordem_tri(tri)
    meses = f"{MESES[3 * n - 3]} a {MESES[3 * n - 1]}"
    return f"{meses} de {ano}" if com_ano else meses


def _lista(itens: list[str]) -> str:
    return itens[0] if len(itens) == 1 else ", ".join(itens[:-1]) + " e " + itens[-1]


def _trimestres_ausentes(tris: list[str]) -> str:
    """'de abril a junho e de julho a setembro de 2024': the quarters in `tris` order, the year
    said once when they share it."""
    um_ano = len({t[2:] for t in tris}) == 1
    partes = [f"de {_trimestre_por_extenso(t, com_ano=not um_ano)}" for t in tris]
    if um_ano:
        partes[-1] += f" de {tris[0][2:]}"
    return _lista(partes)


NOME_IGR = "Índice Geral de Reclamações (IGR)"
NOME_RESSARCIMENTO = "índice de efetivo pagamento do ressarcimento ao SUS"


def referencias(
    competencia_igr: str | None, trimestre_igr: str | None, competencia_ressarcimento: str | None
) -> list[Periodo]:
    """The current series of each frequency: the newest month of the IGR and of the SUS
    reimbursement index, and the newest closed quarter of the IGR (all three months in the file)."""
    out = []
    if competencia_igr:
        out.append(
            Periodo(
                "mes",
                _ordem_mes(competencia_igr),
                f"o último mês do {NOME_IGR} é {_mes_por_extenso(competencia_igr)}",
            )
        )
    if competencia_ressarcimento:
        out.append(
            Periodo(
                "mes",
                _ordem_mes(competencia_ressarcimento),
                f"o último mês do {NOME_RESSARCIMENTO} é"
                f" {_mes_por_extenso(competencia_ressarcimento)}",
            )
        )
    if trimestre_igr:
        out.append(
            Periodo(
                "trimestre",
                _ordem_trimestre(trimestre_igr),
                f"o último trimestre completo do {NOME_IGR} é o de"
                f" {_trimestre_por_extenso(trimestre_igr)}",
            )
        )
    return out


def _ultimo_trimestre(recl: dict[str, list[dict]]) -> str | None:
    """The quarter of the complaint index: every operator's entry has the same one."""
    return next((lst[0]["trimestre"] for lst in recl.values() if lst), None)


def _ultima_competencia(ress: dict[str, dict]) -> str | None:
    return max((c for r in ress.values() if (c := r["competencia"])), default=None)


def _url(root: Path, dia: str, nome: str) -> str:
    """The source URL of `nome`: from ESTADO.tsv, else from the FONTES.tsv of the copy's day."""
    if url := ev.source_url(root, nome):
        return url
    fontes = root / dia / "FONTES.tsv"
    if fontes.is_file():
        for line in fontes.read_text(encoding="utf-8").splitlines():
            cols = line.split("\t")
            if cols[0] == nome and len(cols) > 1:
                return cols[1]
    return ""


def fora_itens(root: Path, refs: list[Periodo] | None = None) -> list[dict]:
    """The series the ANS stopped updating: [{assunto, texto, url, ultimo}].

    A series counts as stopped when its newest period is more than one period behind the newest
    period of the current series of the same frequency (`referencias`; without `refs`, read from the
    copy): the resolution rate and the penalties (by the month of the last decision) against the
    IGR and SUS reimbursement months, the coverage guarantee against the IGR's closed quarter. A
    series that resumed is left out, and so is one with no stored copy or nothing to compare with.
    `texto` names the last period, the day of the copy read (or of the check by hand), the period
    compared with, and, for the coverage guarantee, the quarters missing between the first and the
    last in the file.
    """
    if refs is None:
        recl = reclamacoes(root)
        ress, _ = ressarcimento(root)
        refs = referencias(
            recl.competencia, _ultimo_trimestre(recl.por_operadora), _ultima_competencia(ress)
        )
    candidatos = []  # (assunto, freq, ordem, ultimo, url, texto without the comparison)
    versoes = snapshots.versions(root, TR)
    if versoes:
        dia, path = versoes[-1]
        if meses := [c for r in ev.rows(path) if (c := r["CD_COMPETENCIA"].strip())]:
            ultimo = max(meses)
            candidatos.append(
                (
                    "taxa_de_resolutividade",
                    "mes",
                    _ordem_mes(ultimo),
                    ultimo,
                    _url(root, dia, TR),
                    "Taxa de resolutividade: o último mês no arquivo da ANS (cópia coletada em"
                    f" {_br(dia)}) é {_mes_por_extenso(ultimo)}",
                )
            )
    versoes = snapshots.versions(root, GARANTIA)
    if versoes:
        dia, path = versoes[-1]
        fins = {f for r in ev.rows(path) if (f := r["DT_FIM_COMPETENCIA"].strip())}
        if fins:
            ordens = {_ordem_trimestre(trimestre(f[:7])) for f in fins}
            ultimo = trimestre(max(fins)[:7])
            ausentes = [
                f"{o % 4 + 1}T{o // 4}" for o in range(min(ordens), max(ordens)) if o not in ordens
            ]
            texto = (
                "Garantia de atendimento: o último trimestre no arquivo da ANS (cópia coletada em"
                f" {_br(dia)}) é o de {_trimestre_por_extenso(ultimo)}"
            )
            if ausentes:
                artigo = "o" if len(ausentes) == 1 else "os"
                texto += f", e o arquivo não traz {artigo} {_trimestres_ausentes(ausentes)}"
            candidatos.append(
                (
                    "garantia_de_atendimento",
                    "trimestre",
                    _ordem_trimestre(ultimo),
                    ultimo,
                    _url(root, dia, GARANTIA),
                    texto,
                )
            )
    decisao = PENALIDADES["ultima_decisao"]
    candidatos.append(
        (
            "penalidades",
            "mes",
            _ordem_mes(decisao),
            decisao,
            PENALIDADES["url"],
            "Penalidades aplicadas: a última decisão no arquivo da ANS (conferido em"
            f" {_br(PENALIDADES['conferido_em'])}) é de {_br(decisao)}",
        )
    )
    out = []
    for assunto, freq, ordem, ultimo, url, texto in candidatos:
        ref = max((p for p in refs if p.freq == freq), key=lambda p: p.ordem, default=None)
        if ref is None or ref.ordem - ordem <= 1:
            continue
        out.append(
            {"assunto": assunto, "texto": f"{texto}; {ref.frase}.", "url": url, "ultimo": ultimo}
        )
    return out


def fora(root: Path, refs: list[Periodo] | None = None) -> list[str]:
    """The sentences of `fora_itens`, as the older readers of `fora` take them."""
    return [i["texto"] for i in fora_itens(root, refs)]


def operadoras(root: Path, todos: list[Evento]) -> list[dict]:
    """Active operators plus those cancelled in the last five years."""
    hoje = date.fromisoformat(snapshots.days(root)[-1])
    limite = hoje - timedelta(days=365 * CANCELADAS_ANOS)
    recl, beneficiarios, competencia, ano_antes = reclamacoes(root)
    listas = listas_rn623(root)
    notas, _ = idss(root)
    ress, ress_arquivo = ressarcimento(root)
    fora_lista = fora_itens(
        root, referencias(competencia, _ultimo_trimestre(recl), _ultima_competencia(ress))
    )
    por_reg: dict[str, list[Evento]] = defaultdict(list)
    for e in todos:
        if e.registro:
            por_reg[e.registro].append(e)

    idss_path = snapshots.latest(root, IDSS)
    fontes = {
        "cadastro": ev.source_url(root, ev.ATIVAS),
        "cancelamentos": ev.source_url(root, ev.CANCELADAS),
        "reclamacoes": ev.source_url(root, IGR),
        "idss": ev.source_url(root, idss_path.name) if idss_path else "",
        "ressarcimento": ev.source_url(root, ress_arquivo) if ress_arquivo else "",
    }
    out = []
    for name, situacao in ((ev.ATIVAS, "ativa"), (ev.CANCELADAS, "cancelada")):
        path = snapshots.latest(root, name)
        for r in ev.rows(path) if path else []:
            reg = ev.registro(r["REGISTRO_OPERADORA"])
            if not reg:
                continue
            cancelamento = None
            if situacao == "cancelada":
                dia = r["DATA_DESCREDENCIAMENTO"].strip()
                if not dia or date.fromisoformat(dia) < limite:
                    continue
                cancelamento = {"data": dia, "motivo": r["MOTIVO_DO_DESCREDENCIAMENTO"].strip()}
            eventos_op = sorted(por_reg.get(reg, []), key=lambda e: (e.data, e.id), reverse=True)
            vigentes = [
                e
                for e in eventos_op
                if e.tipo == "portabilidade" and e.detalhes.get("Situação") == "vigente"
            ]
            out.append(
                {
                    "registro": reg,
                    "nome": r["RAZAO_SOCIAL"].strip(),
                    "fantasia": r["NOME_FANTASIA"].strip() or None,
                    "cnpj": r["CNPJ"].strip(),
                    "modalidade": r["MODALIDADE"].strip(),
                    "municipio": r["CIDADE"].strip() or None,
                    "uf": r["UF"].strip() or None,
                    "registrada_em": r["DATA_REGISTRO_ANS"].strip() or None,
                    "situacao": situacao,
                    "cancelamento": cancelamento,
                    "beneficiarios": beneficiarios.get(reg),
                    "beneficiarios_em": competencia if reg in beneficiarios else None,
                    "beneficiarios_ano_antes": ano_antes.get(reg),
                    "reclamacoes": recl.get(reg, []),
                    "meta_rn623": meta_rn623(recl.get(reg, []), listas),
                    "idss": notas.get(reg),
                    "ressarcimento": ress.get(reg),
                    "portabilidade_vigente": [
                        {"ro": e.chave, "data": e.data.isoformat(), "link": e.link}
                        for e in vigentes
                    ],
                    "eventos": [_evento_curto(e) for e in eventos_op],
                    "fontes": fontes,
                    "fora": [i["texto"] for i in fora_lista],
                    "fora_itens": fora_lista,
                }
            )
    out.sort(key=lambda o: o["registro"])
    return out


def indice(registros: list[dict]) -> list[dict]:
    """Small search index for the portal: name, trade name, place and size."""
    return [
        {
            "registro": o["registro"],
            "nome": o["nome"],
            "fantasia": o["fantasia"],
            "uf": o["uf"],
            "municipio": o["municipio"],
            "modalidade": o["modalidade"],
            "situacao": o["situacao"],
            "beneficiarios": o["beneficiarios"],
        }
        for o in registros
    ]
