
# -*- coding: utf-8 -*-
import os
import re
import json
import uuid
import traceback
from datetime import datetime
from collections import Counter
from math import sqrt
from werkzeug.middleware.proxy_fix import ProxyFix

import numpy as np
import pandas as pd
import networkx as nx

from scipy import sparse
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
app.wsgi_app = ProxyFix(
    app.wsgi_app,
    x_prefix=1
)
UPLOAD_FOLDER = "uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

TOP_N = 250
K_REF = 5
W_KOS = 2
W_KOP = 3
MIN_KW = 3

# =========================================================
# UTILITAS
# =========================================================

def read_csv(file):
    return pd.read_csv(
        file,
        dtype=str,
        keep_default_na=False,
        encoding="utf-8-sig"
    )

def normalize(text):
    text = str(text).lower()
    text = re.sub(r"[^a-z0-9 ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()

def safe_int(value):
    try:
        return int(value)
    except Exception:
        return 0

def author_label(author, year):
    authors = str(author).split(";")
    first = authors[0].strip() if authors else "Unknown"
    first = first.split(",")[0].strip()

    if not first:
        first = "Unknown"

    return f"{first} ({year or 'n.d.'})"

def reference_label(title, year):
    title = str(title).strip()

    if not title:
        title = "Untitled reference"

    if len(title) > 42:
        title = title[:42] + "..."

    return f"{title} ({year or 'n.d.'})"

def validate_columns(df, required, filename):
    missing = [col for col in required if col not in df.columns]

    if missing:
        raise ValueError(
            f"File {filename} tidak memiliki kolom: "
            + ", ".join(missing)
        )

def make_pairs(matrix, minimum):
    matrix = sparse.triu(matrix, k=1).tocoo()

    result = []

    for a, b, weight in zip(
        matrix.row,
        matrix.col,
        matrix.data
    ):
        if weight >= minimum:
            result.append(
                (int(a), int(b), int(weight))
            )

    return result

# =========================================================
# PEMBENTUKAN NETWORK
# =========================================================

def build_network(edges, info, top=TOP_N):

    strength = Counter()

    for a, b, weight in edges:
        strength[a] += weight
        strength[b] += weight

    keep = {
        node
        for node, _ in strength.most_common(top)
    }

    filtered_edges = [
        (a, b, weight)
        for a, b, weight in edges
        if a in keep and b in keep
    ]

    graph = nx.Graph()

    graph.add_weighted_edges_from(filtered_edges)

    if graph.number_of_nodes() == 0:
        return {
            "nodes": [],
            "edges": [],
            "mod": 0,
            "dens": 0,
            "count_nodes": 0,
            "count_edges": 0
        }

    # Klaster Louvain
    communities = nx.community.louvain_communities(
        graph,
        weight="weight",
        seed=1
    )

    communities = sorted(
        communities,
        key=len,
        reverse=True
    )

    cluster_map = {}

    for cluster_id, community in enumerate(communities):
        for node in community:
            cluster_map[node] = cluster_id

    modularity = nx.community.modularity(
        graph,
        communities,
        weight="weight"
    )

    betweenness = nx.betweenness_centrality(
        graph,
        weight=None
    )

    ids = list(graph.nodes)
    index = {
        node: i
        for i, node in enumerate(ids)
    }

    nodes = []

    for node in ids:

        item = info.get(node, {})

        nodes.append({
            "id": index[node],
            "l": item.get("l", str(node)),
            "t": item.get("t", ""),
            "w": int(strength[node]),
            "c": int(cluster_map[node]),
            "b": round(betweenness[node], 4),
            "d": int(graph.degree(node)),
            "y": item.get("y", 1)
        })

    result_edges = [
        [
            index[a],
            index[b],
            int(weight)
        ]
        for a, b, weight in filtered_edges
    ]

    return {
        "nodes": nodes,
        "edges": result_edges,
        "mod": round(modularity, 4),
        "dens": round(nx.density(graph), 4),
        "count_nodes": graph.number_of_nodes(),
        "count_edges": graph.number_of_edges()
    }

# =========================================================
# ANALISIS KO-KATA KUNCI DAN KO-PENULISAN
# =========================================================

def build_cooccurrence(meta, column, normalizer):

    documents = []

    for value in meta[column]:

        values = re.split(r";|\|", str(value))

        cleaned = sorted({
            normalizer(x)
            for x in values
            if str(x).strip()
        })

        documents.append(cleaned)

    frequency = Counter(
        item
        for document in documents
        for item in document
    )

    allowed = {
        item
        for item, count in frequency.items()
        if count >= MIN_KW
    }

    pair_counts = Counter()

    for document in documents:

        selected = [
            item
            for item in document
            if item in allowed
        ]

        for i, a in enumerate(selected):

            for b in selected[i + 1:]:

                if a != b:
                    pair_counts[(a, b)] += 1

    edges = [
        (a, b, weight)
        for (a, b), weight in pair_counts.items()
    ]

    info = {
        item: {
            "l": item,
            "t": f"{item} ({frequency[item]} paper)",
            "y": 1
        }
        for item in allowed
    }

    return build_network(edges, info)

# =========================================================
# PROSES UTAMA
# =========================================================

def process_data(metadata_file, references_file):

    meta = read_csv(metadata_file)
    refs = read_csv(references_file)

    validate_columns(
        meta,
        ["id_studi", "title", "year"],
        "metadata"
    )

    validate_columns(
        refs,
        ["id_studi", "ref_id", "ref_title"],
        "referensi"
    )

    # Kolom opsional
    optional_meta = [
        "doi",
        "openalex_id",
        "keywords",
        "authors",
        "journal"
    ]

    for column in optional_meta:
        if column not in meta.columns:
            meta[column] = ""

    optional_refs = [
        "ref_year",
        "ref_doi",
        "ref_openalex_id"
    ]

    for column in optional_refs:
        if column not in refs.columns:
            refs[column] = ""

    meta["id_studi"] = meta["id_studi"].astype(str)
    refs["id_studi"] = refs["id_studi"].astype(str)

    meta = meta.drop_duplicates(
        subset=["id_studi"]
    ).reset_index(drop=True)

    meta_ids = set(meta["id_studi"])

    refs = refs[
        refs["id_studi"].isin(meta_ids)
    ].copy()

    refs = refs[
        refs["ref_title"].astype(str).str.strip() != ""
    ].copy()

    if meta.empty:
        raise ValueError("Metadata tidak memiliki paper.")

    if refs.empty:
        raise ValueError("Tidak ditemukan referensi.")

    # Membuat ID referensi jika kosong
    for index, row in refs.iterrows():

        if not str(row["ref_id"]).strip():

            if row["ref_doi"].strip():
                refs.at[index, "ref_id"] = (
                    "doi:" + row["ref_doi"].lower()
                )
            else:
                refs.at[index, "ref_id"] = (
                    "t:" + normalize(row["ref_title"])
                )

    sid = {
        study_id: index
        for index, study_id in enumerate(meta["id_studi"])
    }

    unique_refs = list(
        dict.fromkeys(refs["ref_id"].tolist())
    )

    rid = {
        reference_id: index
        for index, reference_id in enumerate(unique_refs)
    }

    refs = refs.drop_duplicates(
        subset=["id_studi", "ref_id"]
    ).reset_index(drop=True)

    rinfo = (
        refs.groupby("ref_id")
        .agg(
            title=("ref_title", "first"),
            year=("ref_year", "first"),
            doi=("ref_doi", "first")
        )
    )

    # Informasi paper
    sinfo = {}

    for index, row in meta.iterrows():

        sinfo[index] = {
            "l": author_label(
                row["authors"],
                row["year"]
            ),
            "t": row["title"],
            "y": 1
        }

    # Matriks paper x referensi
    rows = [
        sid[study]
        for study in refs["id_studi"]
    ]

    cols = [
        rid[reference]
        for reference in refs["ref_id"]
    ]

    B = sparse.coo_matrix(
        (
            np.ones(len(rows)),
            (rows, cols)
        ),
        shape=(len(meta), len(rid))
    ).tocsr()

    B.data[:] = 1

    cited = np.asarray(
        B.sum(axis=0)
    ).ravel()

    # =====================================================
    # 1. KO-SITASI
    # =====================================================

    keep = np.where(cited >= K_REF)[0]

    if len(keep):

        matrix = (
            B[:, keep].T @ B[:, keep]
        ).tocsr()

        pairs = make_pairs(
            matrix,
            W_KOS
        )

    else:
        pairs = []

    kos_edges = [
        (
            int(keep[a]),
            int(keep[b]),
            weight
        )
        for a, b, weight in pairs
    ]

    cinfo = {}

    for index in keep:

        reference_id = unique_refs[index]
        row = rinfo.loc[reference_id]

        cinfo[int(index)] = {
            "l": reference_label(
                row["title"],
                row["year"]
            ),
            "t": row["title"],
            "y": 0
        }

    kos = build_network(
        kos_edges,
        cinfo
    )

    # Tabel ko-sitasi
    top_pairs = sorted(
        kos_edges,
        key=lambda item: item[2],
        reverse=True
    )[:500]

    table = []

    for a, b, weight in top_pairs:

        similarity = weight / sqrt(
            max(cited[a], 1) * max(cited[b], 1)
        )

        table.append({
            "a": cinfo[a]["l"],
            "ta": cinfo[a]["t"],
            "b": cinfo[b]["l"],
            "tb": cinfo[b]["t"],
            "weight": int(weight),
            "cosine": round(similarity, 4)
        })

    # =====================================================
    # 2. KOPLING BIBLIOGRAFIS
    # =====================================================

    kop_matrix = (B @ B.T).tocsr()

    kop_pairs = make_pairs(
        kop_matrix,
        W_KOP
    )

    kop = build_network(
        kop_pairs,
        sinfo
    )

    # =====================================================
    # 3. JARINGAN SITASI LANGSUNG
    # =====================================================

    doi_map = {}
    openalex_map = {}
    title_map = {}

    for index, row in meta.iterrows():

        if row["doi"].strip():
            doi_map[row["doi"].lower().strip()] = index

        if row["openalex_id"].strip():
            openalex_map[row["openalex_id"].strip()] = index

        title_map[
            normalize(row["title"])
        ] = index

    direct_edges = []
    external_counts = Counter()

    for row in refs.itertuples():

        source = sid[row.id_studi]

        target = None

        if row.ref_doi.strip():
            target = doi_map.get(
                row.ref_doi.lower().strip()
            )

        if target is None and row.ref_openalex_id.strip():
            target = openalex_map.get(
                row.ref_openalex_id.strip()
            )

        if target is None and str(row.ref_id).startswith("t:"):
            target = title_map.get(
                normalize(row.ref_title)
            )

        if target is not None and target != source:

            direct_edges.append(
                (source, target, 1)
            )

        elif target is None:

            reference_index = rid[row.ref_id]

            if cited[reference_index] >= K_REF:
                external_counts[reference_index] += 1

    inner_citations = len(set(direct_edges))

    external_top = {
        index
        for index, count in external_counts.most_common(120)
    }

    direct_info = dict(sinfo)

    for index in external_top:

        reference_id = unique_refs[index]
        row = rinfo.loc[reference_id]

        node_id = 10**6 + index

        direct_info[node_id] = {
            "l": reference_label(
                row["title"],
                row["year"]
            ),
            "t": row["title"],
            "y": 0
        }

        for study, reference_id_row in zip(
            refs["id_studi"],
            refs["ref_id"]
        ):

            if reference_id_row == reference_id:

                direct_edges.append(
                    (
                        sid[study],
                        node_id,
                        1
                    )
                )

    sit = build_network(
        list(set(direct_edges)),
        direct_info,
        400
    )

    # =====================================================
    # 4. KO-KATA KUNCI
    # =====================================================

    kw = build_cooccurrence(
        meta,
        "keywords",
        lambda x: x.strip().lower()
    )

    # =====================================================
    # 5. KO-PENULISAN
    # =====================================================

    au = build_cooccurrence(
        meta,
        "authors",
        lambda x: x.strip()
    )

    # =====================================================
    # STATISTIK
    # =====================================================

    top_refs = []

    for index in np.argsort(-cited)[:20]:

        reference_id = unique_refs[index]
        row = rinfo.loc[reference_id]

        top_refs.append({
            "label": reference_label(
                row["title"],
                row["year"]
            ),
            "title": row["title"],
            "count": int(cited[index])
        })

    year_counts = (
        meta["year"]
        .replace("", "Unknown")
        .value_counts()
        .to_dict()
    )

    journal_counts = (
        meta["journal"]
        .replace("", "Unknown")
        .value_counts()
        .head(10)
        .to_dict()
    )

    summary = {
        "n": len(meta),
        "nref": int((B.sum(axis=1) > 0).sum()),
        "tot": int(B.sum()),
        "uniq": len(unique_refs),
        "k2": int((cited >= 2).sum()),
        "pairs": len(kos_edges),
        "inner": inner_citations,
        "toprefs": top_refs,
        "year": dict(sorted(
            year_counts.items(),
            key=lambda x: str(x[0])
        )),
        "jr": journal_counts,
        "date": datetime.now().strftime(
            "%Y-%m-%d %H:%M"
        )
    }

    return {
        "sum": summary,
        "kos": kos,
        "kop": kop,
        "sit": sit,
        "kw": kw,
        "au": au,
        "tab": table
    }

# =========================================================
# ROUTES
# =========================================================

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/process", methods=["POST"])
def process():

    if "metadata" not in request.files:
        return jsonify({
            "success": False,
            "error": "File metadata belum diunggah."
        }), 400

    if "references" not in request.files:
        return jsonify({
            "success": False,
            "error": "File referensi belum diunggah."
        }), 400

    metadata = request.files["metadata"]
    references = request.files["references"]

    if not metadata.filename.lower().endswith(".csv"):
        return jsonify({
            "success": False,
            "error": "Metadata harus berupa CSV."
        }), 400

    if not references.filename.lower().endswith(".csv"):
        return jsonify({
            "success": False,
            "error": "Referensi harus berupa CSV."
        }), 400

    session_id = str(uuid.uuid4())

    metadata_path = os.path.join(
        UPLOAD_FOLDER,
        session_id + "_metadata.csv"
    )

    references_path = os.path.join(
        UPLOAD_FOLDER,
        session_id + "_references.csv"
    )

    try:

        metadata.save(metadata_path)
        references.save(references_path)

        result = process_data(
            metadata_path,
            references_path
        )

        return jsonify({
            "success": True,
            "data": result
        })

    except Exception as error:

        traceback.print_exc()

        return jsonify({
            "success": False,
            "error": str(error)
        }), 400

    finally:

        for path in [
            metadata_path,
            references_path
        ]:

            if os.path.exists(path):
                os.remove(path)

@app.errorhandler(413)
def too_large(error):

    return jsonify({
        "success": False,
        "error": "Ukuran file melebihi batas 100 MB."
    }), 413

if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=5000,
        debug=False
    )