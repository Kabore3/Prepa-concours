import streamlit as st
import random
import json
import hashlib
import time
import io
import re

from pypdf import PdfReader
from google import genai
from google.genai import types
from supabase import create_client


# ==================================================
# CONFIGURATION
# ==================================================

st.set_page_config(
    page_title="PrépaConcours IA",
    page_icon="🎓",
    layout="wide"
)

MODEL = "gemini-3.8-flash"
BUCKET = "documents-concours"
TAILLE_LOT = 5
MAX_CARACTERES_PAR_DOCUMENT = 18000

MATIERES = [
    "Culture générale", "Histoire", "Géographie", "Français",
    "Mathématiques", "Sciences", "Institutions", "Économie",
    "Droit", "Informatique"
]
TYPES_DOCUMENTS = ["cours", "annale", "corrige"]
NOMBRES = [5, 10, 15, 20, 30, 40, 50]


# ==================================================
# CONNEXIONS
# ==================================================

@st.cache_resource
def get_gemini():
    return genai.Client(api_key=st.secrets["GEMINI_API_KEY"])


@st.cache_resource
def get_storage():
    # service_role reste uniquement côté serveur Streamlit.
    return create_client(
        st.secrets["SUPABASE_URL"],
        st.secrets["SUPABASE_SERVICE_KEY"]
    )


@st.cache_resource
def get_db():
    return create_client(
        st.secrets["SUPABASE_URL"],
        st.secrets["SUPABASE_SERVICE_KEY"]
    )


# ==================================================
# OUTILS DOCUMENTAIRES
# ==================================================

def normaliser_texte(texte):
    texte = str(texte or "").lower()
    texte = re.sub(r"\s+", " ", texte)
    return texte.strip()


def appeler_gemini(prompt):
    client = get_gemini()
    derniere_erreur = None

    for tentative in range(3):
        try:
            response = client.models.generate_content(
                model=MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.2,
                    max_output_tokens=12000
                )
            )
            if not response.text:
                raise ValueError("Gemini a retourné une réponse vide.")
            return json.loads(response.text)
        except Exception as e:
            derniere_erreur = e
            message = str(e).lower()
            temporaire = any(x in message for x in [
                "503", "unavailable", "high demand", "429",
                "resource_exhausted", "500", "502", "504",
                "internal server error"
            ])
            if not temporaire or tentative == 2:
                raise RuntimeError(
                    f"Erreur Gemini : {derniere_erreur}"
                )
            attente = 2 ** (tentative + 1)
            st.warning(
                f"Gemini est momentanément indisponible. "
                f"Nouvelle tentative dans {attente} secondes..."
            )
            time.sleep(attente)

    raise RuntimeError(str(derniere_erreur))


def lister_pdf_storage():
    """Liste les PDF présents à la racine du bucket."""
    storage = get_storage()
    fichiers = storage.storage.from_(BUCKET).list()
    resultat = []
    for fichier in fichiers:
        nom = fichier.get("name", "")
        if nom and nom.lower().endswith(".pdf"):
            resultat.append(nom)
    return sorted(set(resultat))


def extraire_pdf(chemin):
    contenu = get_storage().storage.from_(BUCKET).download(chemin)
    lecteur = PdfReader(io.BytesIO(contenu))
    pages = len(lecteur.pages)
    morceaux = []
    for page in lecteur.pages:
        texte = page.extract_text() or ""
        if texte.strip():
            morceaux.append(texte)
    texte = "\n".join(morceaux)
    return {
        "texte": texte[:MAX_CARACTERES_PAR_DOCUMENT],
        "pages": pages,
        "caracteres": len(texte)
    }


def obtenir_documents_classes(matiere):
    db = get_db()
    resultat = (
        db.table("documents")
        .select("*")
        .eq("matiere", matiere)
        .execute()
    )
    return resultat.data or []


def enregistrer_classement(chemin, matiere, type_document):
    db = get_db()
    ligne = {
        "titre": chemin.split("/")[-1],
        "storage_path": chemin,
        "matiere": matiere,
        "type_document": type_document,
        "statut": "a_traiter"
    }
    db.table("documents").upsert(
        ligne, on_conflict="storage_path"
    ).execute()


def diagnostiquer_document(chemin):
    info = extraire_pdf(chemin)
    if len(info["texte"].strip()) < 100:
        return info, (
            "Peu ou pas de texte détecté. Le PDF est peut-être "
            "un scan : l'OCR n'est pas encore intégré."
        )
    return info, None


# ==================================================
# GENERATION DE QUESTIONS
# ==================================================

def charger_document_classe(chemin):
    db = get_db()
    resultat = (
        db.table("documents")
        .select("*")
        .eq("storage_path", chemin)
        .limit(1)
        .execute()
    )
    if not resultat.data:
        raise ValueError("Document introuvable dans le classement.")
    doc = resultat.data[0]
    info = extraire_pdf(chemin)
    if len(info["texte"].strip()) < 100:
        raise ValueError(
            "Le PDF contient trop peu de texte exploitable. "
            "Il s'agit peut-être d'un scan : l'OCR n'est pas encore intégré."
        )
    doc["texte_extrait"] = info["texte"]
    doc["pages_extraites"] = info["pages"]
    return doc


def obtenir_questions_existantes(matiere):
    resultat = (
        get_db().table("questions")
        .select("question")
        .eq("matiere", matiere)
        .limit(1000)
        .execute()
    )
    return [x.get("question", "") for x in (resultat.data or [])]


def valider_questions_ia(resultat, matiere, document, type_document):
    valides = []
    for q in resultat.get("questions", []):
        question = str(q.get("question", "")).strip()
        options = q.get("options", [])
        bonne = str(q.get("bonne_reponse", "")).strip()
        explication = str(q.get("explication", "")).strip()
        extrait = str(q.get("source_excerpt", "")).strip()

        if not question or not isinstance(options, list) or len(options) != 4:
            continue
        options = [str(x).strip() for x in options]
        if any(not x for x in options) or len(set(options)) != 4:
            continue
        if bonne not in options or not explication or not extrait:
            continue
        if normaliser_texte(extrait) not in normaliser_texte(document["texte_extrait"]):
            continue

        statut = str(q.get("statut_reponse", "a_verifier")).lower().strip()
        if statut not in ("confirmee", "a_verifier"):
            statut = "a_verifier"
        # Une annale sans preuve explicite dans un corrigé reste à vérifier.
        if type_document == "annale" and not q.get("reponse_confirmee_par_corrige", False):
            statut = "a_verifier"
        if type_document == "cours":
            statut = "confirmee"

        valides.append({
            "matiere": matiere,
            "question": question,
            "options": options,
            "bonne_reponse": bonne,
            "explication": explication,
            "source_document": document["titre"],
            "source_path": document["storage_path"],
            "source_excerpt": extrait,
            "source_type": type_document,
            "statut_reponse": statut
        })
    return valides


def traiter_document(matiere, chemin, nombre_cible):
    """Traite un document par lots de 5 et enregistre chaque lot."""
    document = charger_document_classe(chemin)
    type_document = document["type_document"]
    if type_document == "corrige":
        raise ValueError(
            "Un corrigé ne crée pas de questions seul. Il doit être associé "
            "à une annale ; cette association sera traitée séparément."
        )

    # Les corrigés de la même matière sont transmis comme références de réponses.
    corriges = obtenir_documents_classes(matiere)
    contexte_corriges = ""
    for corrige in corriges:
        if corrige.get("type_document") == "corrige":
            try:
                texte_corrige = extraire_pdf(corrige["storage_path"])["texte"]
                contexte_corriges += (
                    f"\n\n--- CORRIGÉ : {corrige['titre']} ---\n{texte_corrige}"
                )
            except Exception:
                pass

    questions_existantes = obtenir_questions_existantes(matiere)
    nb_enregistrees = 0
    nb_doublons = 0
    nb_confirmations_mises_a_jour = 0
    nb_valides = 0
    nb_lots = 0
    erreurs_lots = []

    if type_document == "annale":
        # Extraction séquentielle : questions 1 à 5, puis 6 à 10, etc.
        plages = [(debut, min(debut + TAILLE_LOT - 1, nombre_cible))
                  for debut in range(1, nombre_cible + 1, TAILLE_LOT)]
        max_lots = len(plages)
    else:
        # Pour un cours, quelques lots supplémentaires permettent de compenser les doublons.
        plages = [None] * ((nombre_cible + TAILLE_LOT - 1) // TAILLE_LOT)
        max_lots = len(plages) + 3

    barre = st.progress(0)
    statut_ui = st.empty()
    for index in range(1, max_lots + 1):
        if type_document == "annale":
            plage = plages[index - 1]
            reste = nombre_cible - nb_valides
        else:
            plage = None
            reste = nombre_cible - nb_enregistrees
        quantite = min(TAILLE_LOT, reste)
        if quantite <= 0:
            break

        if type_document == "annale":
            debut, fin = plage
            objectif = (
                f"Extrais les questions numérotées {debut} à {fin} inclusivement. "
                f"Ne remplace pas une question manquante par une autre."
            )
        else:
            debut, fin = None, None
            objectif = f"Crée exactement jusqu'à {quantite} QCM nouveaux à partir du cours."

        prompt = f"""
Tu es un spécialiste des concours directs du Burkina Faso.
Matière : {matiere}
Type du document principal : {type_document}
Objectif : {objectif}

RÈGLES OBLIGATOIRES :
- Travaille uniquement à partir du document principal ci-dessous.
- Pour une ANNALE, extrais les QCM existants sans en inventer ni changer leur sens.
  Conserve les quatre propositions du sujet lorsqu'elles sont présentes.
- Pour un COURS, crée des questions nouvelles, fidèles au cours, sans répétition.
- Chaque question doit avoir exactement quatre propositions distinctes.
- bonne_reponse doit être exactement l'une des quatre propositions.
- Une réponse est "confirmee" uniquement si le corrigé fourni donne clairement
  cette réponse pour cette question. Dans tous les autres cas, statut_reponse="a_verifier".
- Ne prétends jamais qu'une réponse est confirmée si le corrigé ne la confirme pas.
- Si le sujet ne contient pas les quatre choix, ne complète pas en inventant : ignore la question.
- source_excerpt doit être une courte citation exacte du document principal.
- N'invente aucune question pour atteindre artificiellement le nombre demandé.
- Évite les questions déjà présentes dans la banque : {json.dumps(questions_existantes[-100:], ensure_ascii=False)}

DOCUMENT PRINCIPAL ({document['titre']}) :
{document['texte_extrait']}

CORRIGÉS DISPONIBLES (à utiliser seulement pour confirmer les réponses) :
{contexte_corriges if contexte_corriges else "Aucun corrigé classé pour cette matière."}

Retourne uniquement ce JSON :
{{
  "questions": [
    {{
      "question": "texte exact ou reformulé très légèrement",
      "options": ["A", "B", "C", "D"],
      "bonne_reponse": "texte exact d'une proposition",
      "explication": "explication courte",
      "source_excerpt": "citation exacte du document principal",
      "statut_reponse": "confirmee ou a_verifier",
      "reponse_confirmee_par_corrige": true
    }}
  ]
}}
"""
        statut_ui.info(f"Traitement du lot {index}/{max_lots}…")
        try:
            resultat = appeler_gemini(prompt)
            lot = valider_questions_ia(resultat, matiere, document, type_document)
            nb_valides += len(lot)
            nouvelles, doublons, confirmations = enregistrer_questions(lot)
            nb_enregistrees += nouvelles
            nb_doublons += doublons
            nb_confirmations_mises_a_jour += confirmations
            questions_existantes.extend([q["question"] for q in lot])
            nb_lots += 1
        except Exception as e:
            erreurs_lots.append(f"Lot {index} : {e}")
        barre.progress(min(index / max(1, max_lots), 1.0))

    statut_ui.empty()
    barre.empty()
    return {
        "cible": nombre_cible,
        "valides": nb_valides,
        "enregistrees": nb_enregistrees,
        "doublons": nb_doublons,
        "confirmations_mises_a_jour": nb_confirmations_mises_a_jour,
        "lots": nb_lots,
        "erreurs": erreurs_lots,
        "document": document["titre"],
        "type": type_document
    }


def enregistrer_questions(questions):
    db = get_db()
    enregistrees = 0
    doublons = 0

    for q in questions:
        contenu = q["matiere"].lower() + "|" + normaliser_texte(q["question"])
        empreinte = hashlib.sha256(contenu.encode("utf-8")).hexdigest()
        ligne = {
            "matiere": q["matiere"],
            "question": q["question"],
            "options": q["options"],
            "bonne_reponse": q["bonne_reponse"],
            "explication": q["explication"],
            "question_hash": empreinte,
            "source_document": q["source_document"],
            "source_path": q["source_path"],
            "source_excerpt": q["source_excerpt"],
            "source_type": q["source_type"],
            "statut_reponse": q.get("statut_reponse", "a_verifier")
        }
        try:
            db.table("questions").insert(ligne).execute()
            enregistrees += 1
        except Exception as e:
            if "duplicate" in str(e).lower() or "23505" in str(e):
                doublons += 1
                # Si un corrigé fiable est apparu depuis la première extraction,
                # on met à jour la réponse de la question déjà enregistrée.
                if q.get("statut_reponse") == "confirmee":
                    db.table("questions").update({
                        "options": q["options"],
                        "bonne_reponse": q["bonne_reponse"],
                        "explication": q["explication"],
                        "statut_reponse": "confirmee"
                    }).eq("question_hash", empreinte).execute()
                    confirmations_mises_a_jour += 1
            else:
                raise
    return enregistrees, doublons, confirmations_mises_a_jour


def recuperer_questions(matiere, nombre):
    db = get_db()
    resultat = (
        db.table("questions")
        .select("*")
        .eq("matiere", matiere)
        .eq("statut_reponse", "confirmee")
        .limit(1000)
        .execute()
    )
    banque = resultat.data or []
    if len(banque) < nombre:
        raise ValueError(
            f"La banque contient seulement {len(banque)} questions "
            f"pour {matiere}. Il en faut au moins {nombre}. "
            "L'administrateur doit enrichir cette matière."
        )
    return random.sample(banque, nombre)


def compter_questions():
    db = get_db()
    resultat = db.table("questions").select("matiere").limit(5000).execute()
    compte = {m: 0 for m in MATIERES}
    for ligne in resultat.data or []:
        mat = ligne.get("matiere")
        if mat in compte:
            compte[mat] += 1
    return compte


# ==================================================
# SESSION
# ==================================================

for cle, valeur in {
    "exam_questions": [],
    "exam_started": False,
    "exam_finished": False,
    "exam_answers": {}
}.items():
    if cle not in st.session_state:
        st.session_state[cle] = valeur


# ==================================================
# INTERFACE PRINCIPALE
# ==================================================

st.title("🎓 PrépaConcours IA")
st.write(
    "Prépare-toi aux concours directs du Burkina Faso "
    "avec une banque de questions enrichie à partir de documents."
)
st.divider()


# ==================================================
# ADMINISTRATION
# ==================================================

with st.sidebar:
    st.header("Administration")
    mot_de_passe = st.text_input(
        "Mot de passe administrateur", type="password"
    )
    try:
        admin_autorise = (
            bool(mot_de_passe)
            and mot_de_passe == st.secrets["ADMIN_PASSWORD"]
        )
    except Exception:
        admin_autorise = False

    if admin_autorise:
        st.success("Accès administrateur autorisé.")
        st.caption(
            "Les PDF déjà présents dans Supabase Storage sont conservés."
        )

        st.subheader("1. Bibliothèque documentaire")
        try:
            fichiers_storage = lister_pdf_storage()
            documents_db = get_db().table("documents").select("*").execute().data or []
            chemins_classes = {d["storage_path"] for d in documents_db}

            if fichiers_storage:
                st.write(f"PDF trouvés dans le stockage : **{len(fichiers_storage)}**")
                for chemin in fichiers_storage:
                    deja_classe = chemin in chemins_classes
                    with st.expander(
                        f"{'✅' if deja_classe else '📄'} {chemin}"
                    ):
                        if deja_classe:
                            doc_existant = next(
                                d for d in documents_db
                                if d["storage_path"] == chemin
                            )
                            st.caption(
                                f"Matière : {doc_existant['matiere']} | "
                                f"Type : {doc_existant['type_document']}"
                            )
                            if st.button(
                                "Modifier le classement",
                                key=f"modifier_{chemin}"
                            ):
                                st.session_state[f"edit_{chemin}"] = True

                        if (not deja_classe) or st.session_state.get(f"edit_{chemin}", False):
                            mat = st.selectbox(
                                "Matière", MATIERES,
                                key=f"mat_{chemin}"
                            )
                            typ = st.selectbox(
                                "Type de document", TYPES_DOCUMENTS,
                                format_func=lambda x: {
                                    "cours": "Cours",
                                    "annale": "Annale / sujet",
                                    "corrige": "Corrigé"
                                }[x],
                                key=f"type_{chemin}"
                            )
                            if st.button(
                                "Enregistrer le classement",
                                key=f"sauver_{chemin}",
                                use_container_width=True
                            ):
                                try:
                                    enregistrer_classement(chemin, mat, typ)
                                    st.session_state[f"edit_{chemin}"] = False
                                    st.success("Classement enregistré.")
                                    st.rerun()
                                except Exception as e:
                                    st.error(f"Erreur : {e}")
            else:
                st.info("Aucun PDF trouvé à la racine du bucket.")
        except Exception as e:
            st.error(f"Impossible de lire Supabase Storage : {e}")

        st.divider()
        st.subheader("Ajouter un nouveau PDF")
        fichier = st.file_uploader(
            "Choisir un fichier PDF",
            type=["pdf"],
            key="nouveau_pdf"
        )
        if fichier:
            mat_upload = st.selectbox(
                "Matière du nouveau PDF", MATIERES, key="mat_upload"
            )
            type_upload = st.selectbox(
                "Type du nouveau PDF", TYPES_DOCUMENTS,
                format_func=lambda x: {
                    "cours": "Cours",
                    "annale": "Annale / sujet",
                    "corrige": "Corrigé"
                }[x],
                key="type_upload"
            )
            if st.button("Envoyer et classer le PDF", use_container_width=True):
                try:
                    nom = re.sub(r"[^A-Za-z0-9._-]", "_", fichier.name)
                    chemin = nom
                    storage = get_storage()
                    storage.storage.from_(BUCKET).upload(
                        chemin,
                        fichier.getvalue(),
                        {"content-type": "application/pdf", "upsert": "true"}
                    )
                    enregistrer_classement(chemin, mat_upload, type_upload)
                    st.success("PDF envoyé et classé.")
                    st.rerun()
                except Exception as e:
                    st.error(f"Échec de l'envoi : {e}")

        st.divider()
        st.subheader("2. Vérifier les documents")
        mat_diag = st.selectbox(
            "Matière à diagnostiquer", MATIERES, key="mat_diag"
        )
        docs_diag = obtenir_documents_classes(mat_diag)
        if docs_diag:
            choix_diag = st.selectbox(
                "Document", [d["storage_path"] for d in docs_diag],
                key="doc_diag"
            )
            if st.button("Analyser le PDF", use_container_width=True):
                try:
                    with st.spinner("Lecture du PDF..."):
                        info, avertissement = diagnostiquer_document(choix_diag)
                    st.write(f"Pages : **{info['pages']}**")
                    st.write(f"Caractères extraits : **{info['caracteres']}**")
                    if avertissement:
                        st.warning(avertissement)
                    else:
                        st.success("Du texte exploitable a été détecté.")
                        st.text_area(
                            "Aperçu du texte extrait",
                            info["texte"][:2500],
                            height=180
                        )
                except Exception as e:
                    st.error(f"Diagnostic impossible : {e}")
        else:
            st.caption("Aucun document classé dans cette matière.")

        st.divider()
        st.subheader("3. Enrichir la banque de questions")
        mat_gen = st.selectbox(
            "Matière à enrichir", MATIERES, key="mat_gen"
        )
        docs_gen = obtenir_documents_classes(mat_gen)
        if docs_gen:
            labels_docs = {
                d["storage_path"]: f"{d['titre']} — {d['type_document']}"
                for d in docs_gen
            }
            chemin_gen = st.selectbox(
                "Document à traiter", list(labels_docs.keys()),
                format_func=lambda x: labels_docs[x], key="doc_gen"
            )
            doc_selectionne = next(
                d for d in docs_gen if d["storage_path"] == chemin_gen
            )
            if doc_selectionne["type_document"] == "corrige":
                st.info(
                    "Ce document est un corrigé. Il ne doit pas créer de nouvelles questions. "
                    "Il servira à confirmer les réponses des annales."
                )
            else:
                nombre_cible = st.number_input(
                    "Nombre de questions à traiter dans ce document",
                    min_value=1, max_value=200, value=16 if doc_selectionne["type_document"] == "annale" else 20,
                    step=1, key=f"cible_{chemin_gen}"
                )
                if doc_selectionne["type_document"] == "annale":
                    st.caption(
                        "Indique le nombre de QCM présents dans le sujet. "
                        "L'application les extrait par groupes de 5. Les réponses sans corrigé seront marquées « À vérifier »."
                    )
                else:
                    st.caption(
                        "Indique le nombre de nouvelles questions à créer à partir de ce cours. "
                        "Gemini travaille par groupes de 5."
                    )
                if st.button(
                    "Lancer le traitement du document",
                    use_container_width=True
                ):
                    try:
                        with st.spinner("Traitement progressif du document…"):
                            bilan = traiter_document(
                                mat_gen, chemin_gen, int(nombre_cible)
                            )
                        st.success(
                            f"Traitement terminé : {bilan['enregistrees']} nouvelle(s) question(s) enregistrée(s)."
                        )
                        st.write(
                            f"**Document :** {bilan['document']}\n"
                            f"**Cible :** {bilan['cible']}  |  **Questions valides reçues :** {bilan['valides']}\n"
                            f"**Enregistrées :** {bilan['enregistrees']}  |  **Doublons ignorés :** {bilan['doublons']}\n"
                            f"**Réponses confirmées après corrigé :** {bilan['confirmations_mises_a_jour']}\n"
                            f"**Lots traités :** {bilan['lots']}"
                        )
                        if (
                            (bilan["type"] == "annale" and bilan["valides"] < bilan["cible"])
                            or (bilan["type"] == "cours" and bilan["enregistrees"] < bilan["cible"])
                        ):
                            st.warning(
                                "Le nombre cible n'a pas été atteint. Certaines questions peuvent être absentes, "
                                "illisibles ou non conformes. Consulte le bilan avant de relancer le traitement."
                            )
                        if bilan["erreurs"]:
                            for erreur in bilan["erreurs"]:
                                st.error(erreur)
                        st.info(
                            "Les questions issues d'un cours sont confirmées par la source. "
                            "Les réponses d'annales sans confirmation explicite dans un corrigé restent « À vérifier » "
                            "et ne sont pas proposées aux candidats dans les examens."
                        )
                    except Exception as e:
                        st.error(str(e))
        else:
            st.info("Aucun document classé dans cette matière.")

        st.divider()
        st.subheader("4. État de la banque")
        try:
            stats = compter_questions()
            for nom_matiere, total in stats.items():
                st.write(f"{nom_matiere} : **{total}** question(s) au total")
            resultat_statuts = get_db().table("questions").select("statut_reponse").limit(5000).execute()
            lignes_statuts = resultat_statuts.data or []
            confirmees = sum(1 for x in lignes_statuts if x.get("statut_reponse") == "confirmee")
            a_verifier = sum(1 for x in lignes_statuts if x.get("statut_reponse") == "a_verifier")
            st.caption(f"Réponses confirmées : {confirmees} | À vérifier : {a_verifier}")
        except Exception as e:
            st.caption(f"Statistiques indisponibles : {e}")

    elif mot_de_passe:
        st.error("Mot de passe incorrect.")


# ==================================================
# EXAMEN
# ==================================================

if not st.session_state.exam_started:
    st.subheader("Créer un examen")
    matiere = st.selectbox("Choisir la matière", MATIERES)
    nombre = st.selectbox("Nombre de questions", NOMBRES, index=1)
    st.caption(
        "Les examens utilisent uniquement les questions déjà enregistrées. "
        "Aucun PDF n'est à choisir et Gemini n'intervient pas pendant l'examen."
    )

    if st.button(
        "📝 Commencer l'examen",
        type="primary",
        use_container_width=True
    ):
        try:
            with st.spinner("Préparation de votre examen..."):
                questions = recuperer_questions(matiere, nombre)
                random.shuffle(questions)
                st.session_state.exam_questions = questions
                st.session_state.exam_answers = {}
                st.session_state.exam_finished = False
                st.session_state.exam_started = True
            st.rerun()
        except Exception as e:
            st.error(str(e))


elif st.session_state.exam_started and not st.session_state.exam_finished:
    questions = st.session_state.exam_questions
    st.subheader("📝 Examen en cours")
    st.write(f"**Matière :** {questions[0]['matiere']}")
    st.write(f"**Nombre de questions :** {len(questions)}")
    st.info(
        "Les bonnes réponses et les explications seront affichées "
        "après la validation."
    )

    with st.form("formulaire_examen"):
        reponses_temp = {}
        for i, q in enumerate(questions):
            st.markdown(f"**Question {i + 1} :** {q['question']}")
            reponses_temp[i] = st.radio(
                "Choisis une réponse :",
                q["options"],
                index=None,
                key=f"reponse_{i}",
                label_visibility="collapsed"
            )
            st.divider()

        validation = st.form_submit_button(
            "Valider mon examen",
            type="primary",
            use_container_width=True
        )

    if validation:
        st.session_state.exam_answers = reponses_temp
        st.session_state.exam_finished = True
        st.rerun()


elif st.session_state.exam_finished:
    questions = st.session_state.exam_questions
    bonnes = 0
    erreurs = []

    for i, q in enumerate(questions):
        reponse = st.session_state.exam_answers.get(i)
        if reponse == q["bonne_reponse"]:
            bonnes += 1
        else:
            erreurs.append({
                "numero": i + 1,
                "question": q["question"],
                "reponse": reponse,
                "bonne": q["bonne_reponse"],
                "explication": q["explication"],
                "source": q.get("source_document", ""),
                "statut_reponse": q.get("statut_reponse", "a_verifier")
            })

    total = len(questions)
    pourcentage = round((bonnes / total) * 100, 2) if total else 0

    st.subheader("📊 Résultat de l'examen")
    st.metric("Votre note", f"{bonnes} / {total}")
    st.progress(pourcentage / 100)
    st.write(f"**Taux de réussite : {pourcentage} %**")
    st.write(f"Bonnes réponses : {bonnes}")
    st.write(f"Mauvaises réponses ou questions non répondues : {len(erreurs)}")

    nb_a_verifier = sum(1 for q in questions if q.get("statut_reponse") == "a_verifier")
    if nb_a_verifier:
        st.warning(
            f"Attention : {nb_a_verifier} question(s) de cet examen ont une réponse à vérifier. "
            "Elles ne sont normalement pas sélectionnées pour les examens."
        )
    if not erreurs:
        st.success("Excellent ! Toutes les réponses sont correctes.")
    else:
        st.subheader("❌ Questions à revoir")
        for erreur in erreurs:
            st.markdown(
                f"**Question {erreur['numero']} :** {erreur['question']}"
            )
            st.write(
                "Votre réponse : "
                + (erreur["reponse"] if erreur["reponse"] else "Non répondu")
            )
            st.success(f"Bonne réponse : {erreur['bonne']}")
            if erreur.get("statut_reponse") == "a_verifier":
                st.warning("Réponse à vérifier : elle n'est pas confirmée par un corrigé.")
            st.info(f"Explication : {erreur['explication']}")
            if erreur["source"]:
                st.caption(f"Document source : {erreur['source']}")
            st.divider()

    if st.button(
        "Créer un nouvel examen",
        type="primary",
        use_container_width=True
    ):
        st.session_state.exam_questions = []
        st.session_state.exam_answers = {}
        st.session_state.exam_started = False
        st.session_state.exam_finished = False
        st.rerun()
