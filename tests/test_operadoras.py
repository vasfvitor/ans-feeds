import json

import pytest
from conftest import SNAPSHOTS, write_day

from ans_feeds import eventos, operadoras, portabilidade, snapshots

IGR_HEAD = (
    "REGISTRO_OPERADORA;RAZAO_SOCIAL;COBERTURA;IGR;QTD_RECLAMACOES;QTD_BENEFICIARIOS;"
    "PORTE_OPERADORA;COMPETENCIA;COMPETENCIA_BENEFICIARIO;DT_ATUALIZACAO\n"
)


def igr_row(reg, nips, benef, mes, porte="Pequeno", cob="Assistência médica"):
    return f'"{reg}";"X";"{cob}";0,00;{nips};{benef};"{porte}";"{mes}";"{mes}";"2026-10-07"\n'


def test_numero_and_trimestre():
    assert operadoras.numero("0,8112") == 0.8112
    assert operadoras.numero("91,31%") == 91.31
    assert operadoras.numero("1.234,50") == 1234.5
    assert operadoras.numero("ND") is None and operadoras.numero("") is None
    assert operadoras.trimestre("2026-09") == "3T2026"
    assert operadoras.trimestre("2026-01") == "1T2026"


def test_quarterly_index_and_peer_median(tree):
    linhas = [IGR_HEAD]
    for mes in ("2026-07", "2026-08", "2026-09"):
        linhas += [
            igr_row("000001", 3, 100000, mes),  # (9/3)/100000*1e5 = 3.00
            igr_row("000002", 6, 100000, mes),  # 6.00
            igr_row("000003", 30, 100000, mes),  # 30.00
        ]
    linhas.append(igr_row("000004", 1, 1000, "2026-09"))  # one month only: no quarter
    write_day(tree, "2026-10-22", {operadoras.IGR: "".join(linhas)})
    recl, benef, _, _ = operadoras.reclamacoes(tree)
    (r,) = recl["000003"]
    assert r["trimestre"] == "3T2026" and r["indice"] == 30.0 and r["reclamacoes"] == 90
    assert r["mediana_mesmo_porte"] == 6.0 and r["operadoras_mesmo_porte"] == 3
    assert r["cobertura"] == "médico-hospitalar"
    assert "000004" not in recl
    assert benef["000001"] == 100000


def por_registro(root):
    todos = (
        eventos.cancelamentos(root)
        + eventos.registros(root)
        + eventos.direcao_tecnica(root)
        + portabilidade.portabilidades(root)[0]
    )
    return {o["registro"]: o for o in operadoras.operadoras(root, todos)}


@pytest.fixture(scope="module")
def reais():
    """Today's snapshots: only invariants are checked on them."""
    return por_registro(SNAPSHOTS)


@pytest.fixture(scope="module")
def congeladas(congelados):
    """The snapshots as of CONGELADO, for the values checked by hand."""
    return por_registro(congelados)


def test_real_counts_and_no_contact_data(reais):
    # Invariants, not a count: the snapshots grow daily (1106 on 2026-10-29, 1105 on 2026-11-01).
    cadop = snapshots.latest(SNAPSHOTS, eventos.ATIVAS)
    ativas = {eventos.registro(r["REGISTRO_OPERADORA"]) for r in eventos.rows(cadop)} - {None, ""}
    assert {r for r, o in reais.items() if o["situacao"] == "ativa"} == ativas
    assert len(ativas) > 1000  # a parse that came out empty or cut short fails here
    texto = json.dumps(list(reais.values()), ensure_ascii=False)
    assert "@" not in texto
    for campo in ("TELEFONE", "telefone", "email", "REPRESENTANTE", "representante"):
        assert campo not in texto


def test_mediservice_by_coverage(congeladas):
    # Checked by hand in pda-023: 38 + 29 + 48 complaints (médico-hospitalar) in Jul-Sep 2026.
    por_cob = {r["cobertura"]: r for r in congeladas["333689"]["reclamacoes"]}
    assert por_cob["médico-hospitalar"]["reclamacoes"] == 115
    assert por_cob["médico-hospitalar"]["indice"] == 39.03
    assert por_cob["odontológica"]["reclamacoes"] == 73 + 83 + 115
    assert len(por_cob["médico-hospitalar"]["serie"]) == 8


def test_univida_in_liquidation(congeladas):
    u = congeladas["422134"]
    assert u["situacao"] == "cancelada"
    assert u["cancelamento"] == {"data": "2026-09-22", "motivo": "Liquidação Extrajudicial"}
    assert u["portabilidade_vigente"]
    assert u["idss"]["valor"] is None and u["idss"]["motivo"]
    assert any(e["tipo"] == "cancelamento" for e in u["eventos"])


def test_sus_index_of_abertta(congeladas):
    # Abertta (314668), checked by hand in the 2026-09 file: pago 4.707.263,65 + parcelado
    # 33.664,10 = cobrado 4.740.927,75, so the ANS index is 100% though not all of it was paid.
    # The 2026-10 file, the one CONGELADO reads, repeats those three totals.
    a = congeladas["314668"]["ressarcimento"]
    assert a["competencia"] == "2026-10"
    assert a["valor_parcelado"] == 33664.10 and a["indice_pagamento"] == 100.0
    assert a["valor_pago"] + a["valor_parcelado"] == pytest.approx(a["valor_cobrado"])


def test_sus_index_counts_the_parcelado_as_paid(reais):
    com_cobranca = [
        o["ressarcimento"]
        for o in reais.values()
        if (o["ressarcimento"] or {}).get("valor_cobrado")
    ]
    assert len(com_cobranca) >= 700  # 733 on the 2026-09 file
    for r in com_cobranca:
        esperado = (r["valor_pago"] + r["valor_parcelado"]) / r["valor_cobrado"] * 100
        assert r["indice_pagamento"] == pytest.approx(esperado, abs=0.01)


def test_index_matches_records(reais):
    idx = operadoras.indice(list(reais.values()))
    assert len(idx) == len(reais)
    assert set(idx[0]) == {
        "registro",
        "nome",
        "fantasia",
        "uf",
        "municipio",
        "modalidade",
        "situacao",
        "beneficiarios",
    }


def test_meta_rn623_needs_every_coverage_under_the_target_or_few_complaints():
    def linha(cob, indice, n):
        return {"trimestre": "3T2026", "cobertura": cob, "indice": indice, "reclamacoes": n}

    mh, od = "médico-hospitalar", "odontológica"
    listas = {"3T2026": ["https://x.invalid/excelencia.pdf"]}
    assert operadoras.meta_rn623([linha(mh, 2.4, 50)], listas)["atingiu"]
    assert operadoras.meta_rn623([linha(mh, 9.0, 3)], {})["atingiu"]  # few complaints
    v = operadoras.meta_rn623([linha(mh, 2.0, 50), linha(od, 0.7, 3)], listas)
    assert not v["atingiu"]  # cumulative: the odontológica side misses
    assert v["meta"] == {mh: 2.4, od: 0.6} and v["listas"] == listas["3T2026"]
    assert operadoras.meta_rn623([linha(mh, None, 0)], {})["atingiu"]
    assert operadoras.meta_rn623([], {}) is None
    sem_meta = [{**linha(mh, 1.0, 1), "trimestre": "1T2031"}]
    assert operadoras.meta_rn623(sem_meta, {}) is None  # no target for that year: no verdict


def test_official_lists_are_found_by_quarter(tree):
    (tree / "ESTADO.tsv").write_text(
        "Lista_OPS_MH_Excelncia__2T2026__GCOMS.pdf\thttps://x.invalid/mh.pdf\n"
        "Lista_OPS_MH_Reduo__2T2026__GCOMS.pdf\thttps://x.invalid/red.pdf\n"
        "Lista_OPS_Excelncia_OD__3T2025__com_texto.pdf\thttps://x.invalid/od.pdf\n"
        "Lista_de_Excelncia_no_relacionamento_com_o_consumidor___assistncia_mdicohospitalar__4T2025"
        ".pdf\thttps://x.invalid/4t.pdf\n",
        encoding="utf-8",
    )
    assert operadoras.listas_rn623(tree) == {
        "2T2026": ["https://x.invalid/mh.pdf"],
        "3T2025": ["https://x.invalid/od.pdf"],
        "4T2025": ["https://x.invalid/4t.pdf"],
    }


def test_clients_a_year_before_the_latest_month(tree):
    linhas = [IGR_HEAD]
    for mes, n in (("2025-08", 999), ("2025-09", 1000), ("2026-08", 900), ("2026-09", 700)):
        linhas.append(igr_row("000001", 0, n, mes))
    linhas.append(igr_row("000002", 0, 50, "2026-09"))  # no row a year before
    write_day(tree, "2026-10-22", {operadoras.IGR: "".join(linhas)})
    r = operadoras.reclamacoes(tree)
    assert r.competencia == "2026-09"
    assert r.beneficiarios["000001"] == 700 and r.beneficiarios_ano_antes["000001"] == 1000
    assert "000002" not in r.beneficiarios_ano_antes
    assert (
        operadoras.mes_antes("2026-01", 12) == "2025-01"
        and operadoras.mes_antes("2026-01", 1) == "2025-12"
    )


REFS = operadoras.referencias("2026-09", "3T2026", "2026-10")
GARANTIA_HEAD = "COMPETENCIA;DT_INICIO_COMPETENCIA;DT_FIM_COMPETENCIA;X\n"
TR_HEAD = "CD_REGISTRO_ANS;CD_COMPETENCIA\n"


def garantia(*trimestres):
    """Rows of the coverage guarantee file, one per (start, end) quarter."""
    return GARANTIA_HEAD + "".join(f'"T";"{i}";"{f}";1\n' for i, f in trimestres)


def test_fora_reads_the_last_period_from_the_stored_copy(tree):
    write_day(
        tree,
        "2026-10-22",
        {operadoras.GARANTIA: garantia(("2024-01-01", "2024-03-31"), ("2024-10-01", "2024-12-31"))},
        at="2026-10-22T10:30:00Z",
    )
    write_day(
        tree,
        "2026-11-10",
        {operadoras.TR: TR_HEAD + '"1";"2019-10"\n"1";"2019-09"\n'},
        at="2026-11-10T10:30:00Z",
    )
    itens = operadoras.fora_itens(tree, REFS)
    assert [(i["assunto"], i["ultimo"]) for i in itens] == [
        ("taxa_de_resolutividade", "2019-10"),
        ("garantia_de_atendimento", "4T2024"),
        ("penalidades", "2025-03-31"),
    ]
    assert [i["url"] for i in itens] == [
        f"https://example.invalid/{operadoras.TR}",
        f"https://example.invalid/{operadoras.GARANTIA}",
        operadoras.PENALIDADES["url"],
    ]
    # the comparison is with the newest current series of the same frequency: the SUS
    # reimbursement month (2026-10) is ahead of the IGR's (2026-09)
    textos = operadoras.fora(tree, REFS)
    assert textos == [i["texto"] for i in itens]
    assert textos == [
        "Taxa de resolutividade: o último mês no arquivo da ANS (cópia coletada em 10/11/2026) é"
        " outubro de 2019; o último mês do índice de efetivo pagamento do ressarcimento ao SUS é"
        " outubro de 2026.",
        "Garantia de atendimento: o último trimestre no arquivo da ANS (cópia coletada em"
        " 22/10/2026) é o de outubro a dezembro de 2024, e o arquivo não traz os de abril a junho"
        " e de julho a setembro de 2024; o último trimestre completo do Índice Geral de"
        " Reclamações (IGR) é o de julho a setembro de 2026.",
        "Penalidades aplicadas: a última decisão no arquivo da ANS (conferido em 22/10/2026) é de"
        " 31/03/2025; o último mês do índice de efetivo pagamento do ressarcimento ao SUS é"
        " outubro de 2026.",
    ]


def test_fora_names_one_missing_quarter_and_the_years(tree):
    write_day(
        tree,
        "2026-10-22",
        {
            operadoras.GARANTIA: garantia(
                ("2022-10-01", "2022-12-31"),
                ("2023-04-01", "2023-06-30"),
                ("2023-07-01", "2023-09-30"),
            )
        },
    )
    assert "e o arquivo não traz o de janeiro a março de 2023;" in operadoras.fora(tree, REFS)[0]
    write_day(
        tree,
        "2026-10-23",
        {operadoras.GARANTIA: garantia(("2022-04-01", "2022-06-30"), ("2023-07-01", "2023-09-30"))},
    )
    assert (
        "e o arquivo não traz os de julho a setembro de 2022, de outubro a dezembro de 2022, de"
        " janeiro a março de 2023 e de abril a junho de 2023;"
    ) in operadoras.fora(tree, REFS)[0]


def test_fora_leaves_out_a_series_that_resumed(tree):
    write_day(
        tree,
        "2026-11-10",
        {
            # a gap, then the ANS resumed: the newest month is one behind the IGR's
            operadoras.TR: TR_HEAD + '"1";"2019-10"\n"1";"2026-09"\n',
            # the newest quarter is the IGR's closed one
            operadoras.GARANTIA: garantia(
                ("2024-10-01", "2024-12-31"), ("2026-07-01", "2026-09-30")
            ),
        },
    )
    assert [i["assunto"] for i in operadoras.fora_itens(tree, REFS)] == ["penalidades"]
    # one month behind is not stopped; two months are
    assert [
        i["assunto"]
        for i in operadoras.fora_itens(tree, operadoras.referencias("2025-04", None, None))
    ] == []
    assert [
        i["assunto"]
        for i in operadoras.fora_itens(tree, operadoras.referencias("2025-05", None, None))
    ] == ["penalidades"]


def test_fora_leaves_out_a_series_with_no_copy_or_nothing_to_compare(tree):
    write_day(tree, "2026-10-22", {"outro.csv": "x"})
    assert [i["assunto"] for i in operadoras.fora_itens(tree, REFS)] == ["penalidades"]
    assert operadoras.fora_itens(tree, []) == []


def test_fora_on_the_frozen_tree(congelados):
    itens = operadoras.fora_itens(congelados)
    assert [i["assunto"] for i in itens] == [
        "taxa_de_resolutividade",
        "garantia_de_atendimento",
        "penalidades",
    ]
    assert all(i["url"].startswith("https://dadosabertos.ans.gov.br/") for i in itens)
    assert itens[1]["texto"].startswith(
        "Garantia de atendimento: o último trimestre no arquivo da ANS (cópia coletada em"
        " 22/10/2026) é o de outubro a dezembro de 2024, e o arquivo não traz os de abril a junho"
        " e de julho a setembro de 2024;"
    )
