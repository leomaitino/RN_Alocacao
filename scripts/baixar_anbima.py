#!/usr/bin/env python3
"""
Completa input/IMAB-HISTORICO.xlsx e input/IMAB5-HISTORICO.xlsx com os dias
que faltam, a partir do "Quadro Resumo" diário do IMA publicado pela ANBIMA
(https://www.anbima.com.br/informacoes/ima/ima-sh.asp → ima-sh-down.asp, CSV).

Uma requisição por dia útil traz todos os índices da família IMA (IMA-B,
IMA-B 5, IRF-M...). As respostas ficam em data/cache_benchmarks/ (ignorado
pelo git), então rodar de novo só busca os dias novos.

O arquivo é regravado no MESMO layout do histórico da ANBIMA (aba "Historico",
colunas Índice / Data de Referência / Número Índice / Variação Diária (%) ...),
que é o que scripts/pipeline_fundos_rf.py e comparador/atualizar_comparador.py
já sabem ler.

Validação antes de gravar: a Variação Diária de cada dia novo precisa bater
com Número Índice(t) / Número Índice(t−1) − 1 (tolerância 0,002 p.p.),
inclusive na emenda com a última linha do arquivo existente. Se não bater,
o arquivo NÃO é alterado.

IHFA não é coberto: a página legada da ANBIMA (informacoes/ihfa/ihfa.asp)
está devolvendo erro de leitura de XML desde pelo menos dez/2026; o IHFA
continua vindo do download manual em data.anbima.com.br → input/IHFA-HISTORICO.xlsx.

Uso:
    python scripts/baixar_anbima.py            # completa até o último dia útil
    python scripts/baixar_anbima.py --ate 2026-12-11
    python scripts/baixar_anbima.py --dry-run  # só mostra o que faria
"""

import argparse
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

BASE = Path(__file__).resolve().parent.parent
INPUT = BASE / 'input'
CACHE = BASE / 'data' / 'cache_benchmarks'
URL = 'https://www.anbima.com.br/informacoes/ima/ima-sh-down.asp'
HEADERS = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AlphaDesk/1.0',
           'Referer': 'https://www.anbima.com.br/informacoes/ima/ima-sh.asp'}
ALVOS = {'IMA-B': INPUT / 'IMAB-HISTORICO.xlsx', 'IMA-B 5': INPUT / 'IMAB5-HISTORICO.xlsx'}
TOL_PP = 0.002  # tolerância (em pontos percentuais) entre variação publicada e a implícita no número-índice


def num(s: str):
    s = (s or '').strip()
    if s in ('', '--', '-'):
        return None
    try:
        return float(s.replace('.', '').replace(',', '.'))
    except ValueError:
        return None


def baixar_dia(d: date) -> dict:
    """Retorna {indice: {...}} do quadro resumo de `d`; {} se feriado / sem dados."""
    CACHE.mkdir(parents=True, exist_ok=True)
    arq = CACHE / f'ima_quadro_{d:%Y%m%d}.csv'
    if arq.exists() and arq.stat().st_size > 300:
        raw = arq.read_bytes()
    else:
        body = {'Tipo': '', 'DataRef': '', 'Pai': 'ima', 'escolha': '2', 'Idioma': 'PT', 'saida': 'csv',
                'Dt_Ref_Ver': f'{d:%Y%m%d}', 'Dt_Ref': f'{d:%d/%m/%Y}'}
        r = requests.post(URL, data=body, headers=HEADERS, timeout=60)
        r.raise_for_status()
        raw = r.content
        if len(raw) > 300 and b'IMA-B' in raw:
            arq.write_bytes(raw)
        time.sleep(0.4)  # gentileza com o servidor
    txt = raw.decode('latin-1')
    linhas = [l for l in txt.splitlines() if l.count(';') >= 5]
    if len(linhas) < 2:
        return {}
    out = {}
    for l in linhas[1:]:
        c = [x.strip() for x in l.split(';')]
        try:
            dref = datetime.strptime(c[1], '%d/%m/%Y').date()
        except (ValueError, IndexError):
            continue
        if dref != d:   # a ANBIMA devolve o último dia disponível quando a data pedida não existe
            continue
        out[c[0]] = {'Índice': c[0], 'Data de Referência': pd.Timestamp(dref), 'Número Índice': num(c[2]),
                     'Variação Diária (%)': num(c[3]), 'Variação no Mês (%)': num(c[4]), 'Variação no Ano (%)': num(c[5]),
                     'Variação 12 Meses (%)': num(c[6]), 'Variação 24 Meses (%)': num(c[7]),
                     'Duration (d.u.)': num(c[9]) if len(c) > 9 else None, 'PMR': num(c[14]) if len(c) > 14 else None}
    return out


def ler_historico(path: Path) -> pd.DataFrame:
    df = pd.read_excel(path, sheet_name=0)
    df.columns = [str(c).strip() for c in df.columns]
    df['Data de Referência'] = pd.to_datetime(df['Data de Referência'], errors='coerce')
    return df.dropna(subset=['Data de Referência']).sort_values('Data de Referência').reset_index(drop=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--ate', default=None, help='última data a buscar (YYYY-MM-DD); padrão = ontem')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    ate = datetime.strptime(a.ate, '%Y-%m-%d').date() if a.ate else date.today() - timedelta(days=1)
    hist = {k: ler_historico(p) for k, p in ALVOS.items() if p.exists()}
    if not hist:
        sys.exit('✗ nenhum histórico em input/ (IMAB-HISTORICO.xlsx / IMAB5-HISTORICO.xlsx)')
    ult = {k: df['Data de Referência'].max().date() for k, df in hist.items()}
    inicio = min(ult.values()) + timedelta(days=1)
    print(f"[baixar_anbima] históricos até {ult} | buscando {inicio} → {ate}")

    novos = {k: [] for k in hist}
    d, n_req, n_vazio = inicio, 0, 0
    while d <= ate:
        if d.weekday() < 5:
            try:
                q = baixar_dia(d); n_req += 1
            except Exception as e:
                sys.exit(f"✗ falha ao baixar {d}: {e} — nada foi gravado")
            if not q:
                n_vazio += 1
            for k in hist:
                if k in q and d > ult[k]:
                    novos[k].append(q[k])
        d += timedelta(days=1)
    print(f"  {n_req} dias úteis consultados | {n_vazio} sem dados (feriados)")

    erro = False
    for k, df in hist.items():
        add = pd.DataFrame(novos[k])
        if add.empty:
            print(f"  {k}: nada novo"); continue
        # validação de continuidade pelo número-índice
        prev = float(df['Número Índice'].iloc[-1])
        pior = 0.0
        for _, r in add.iterrows():
            impl = (r['Número Índice'] / prev - 1) * 100
            pior = max(pior, abs(impl - r['Variação Diária (%)']))
            prev = r['Número Índice']
        ok = pior <= TOL_PP
        print(f"  {k}: +{len(add)} dias ({add['Data de Referência'].min().date()} → {add['Data de Referência'].max().date()}) | "
              f"maior desvio variação×índice {pior:.5f} p.p. {'✓' if ok else '✗ ACIMA DA TOLERÂNCIA'}")
        if not ok:
            erro = True; continue
        if a.dry_run:
            continue
        out = pd.concat([df, add.reindex(columns=df.columns)], ignore_index=True)
        with pd.ExcelWriter(ALVOS[k], engine='openpyxl', datetime_format='DD/MM/YYYY') as w:
            out.to_excel(w, sheet_name='Historico', index=False)
        print(f"    ✓ {ALVOS[k].name} regravado: {len(out)} linhas, até {out['Data de Referência'].max().date()}")
    if erro:
        sys.exit(2)


if __name__ == '__main__':
    main()
