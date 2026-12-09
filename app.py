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

def generer_lot_depuis_documents(matiere):
    documents_classes = obtenir_documents_classes(matiere)
    if not documents_classes:
        raise ValueError(
            f"Aucun document n'est encore classé dans la matière "
            f"{matiere}. Classe d'abord un PDF dans l'administration."
        )

    documents = []
    erreurs = []
    for doc in documents_classes:
        chemin = doc["storage_path"]
        try:
            info = extraire_pdf(chemin)
            if len(info["texte"].strip()) < 100:
                erreurs.append(
                    f"{chemin} : texte insuffisant (scan possible)."
                )
                continue
            documents.append({
                "nom": doc["titre"],
                "chemin": chemin,
                "type": doc["type_document"],
                "texte": info["texte"]
            })
        except Exception as e:
            erreurs.append(f"{chemin} : {e}")

    sources_utilisables = [
        d for d in documents if d["type"] in ("cours", "annale")
    ]
    if not sources_utilisables:
        detail = " ".join(erreurs)
        raise ValueError(
            "Aucun cours ou annale exploitable pour cette matière. "
            "Un corrigé seul ne suffit pas à créer des questions. " + detail
        )

    contexte = ""
    documents_par_nom = {}
    for doc in documents:
        documents_par_nom[doc["nom"]] = doc
        contexte += (
            f"\n\n===== DOCUMENT : {doc['nom']} "
            f"(TYPE : {doc['type']}) =====\n{doc['texte']}\n"
        )

    prompt = f"""
Tu es un spécialiste de la préparation aux concours directs
de la fonction publique du Burkina Faso.

MATIÈRE : {matiere}
OBJECTIF : produire jusqu'à {TAILLE_LOT} QCM nouveaux ou extraits
des documents fournis. Si les sources ne permettent pas d'en produire
au moins un correctement, renvoie une liste vide.

RÈGLES :
- Utilise uniquement les documents fournis.
- Les documents de type cours servent à créer des questions fidèles
  au contenu du cours.
- Les annales servent à extraire les questions existantes ou à les
  reformuler légèrement en QCM sans changer leur sens.
- Les corrigés servent à confirmer les réponses des annales.
- Un corrigé seul ne doit pas être utilisé pour inventer une question.
- Chaque QCM a exactement quatre propositions distinctes.
- Une seule bonne réponse.
- bonne_reponse doit être le texte exact d'une des propositions.
- L'explication doit être courte et fidèle aux sources.
- source_document doit être le nom exact d'un document fourni.
- source_excerpt doit être une citation exacte, présente dans le texte.
- N'invente jamais de citation ni de fait.
- Évite les doublons et les questions trop vagues.
- Si un corrigé ne confirme pas la réponse, indique
  "a_verifier" dans statut_validation.
- Si la réponse est directement confirmée par le cours ou corrigé,
  indique "a_verifier" également : toutes les questions doivent
  rester vérifiables par un administrateur avant publication.

DOCUMENTS :
{contexte}

FORMAT JSON STRICT :
{{
  "questions": [
    {{
      "question": "Question",
      "options": ["A", "B", "C", "D"],
      "bonne_reponse": "Texte exact de la bonne proposition",
      "explication": "Explication",
      "source_document": "Nom exact du document",
      "source_excerpt": "Citation exacte",
      "statut_validation": "a_verifier"
    }}
  ]
}}
Retourne uniquement du JSON valide.
"""
    resultat = appeler_gemini(prompt)
    questions_valides = []

    for q in resultat.get("questions", []):
        question = str(q.get("question", "")).strip()
        options = q.get("options", [])
        bonne = str(q.get("bonne_reponse", "")).strip()
        explication = str(q.get("explication", "")).strip()
        source = str(q.get("source_document", "")).strip()
        extrait = str(q.get("source_excerpt", "")).strip()

        if not question or not isinstance(options, list) or len(options) != 4:
            continue
        options = [str(x).strip() for x in options]
        if len(set(options)) != 4 or bonne not in options:
            continue
        if not explication or source not in documents_par_nom or not extrait:
            continue

        texte_source = normaliser_texte(documents_par_nom[source]["texte"])
        if normaliser_texte(extrait) not in texte_source:
            continue

        doc = documents_par_nom[source]
        questions_valides.append({
            "matiere": matiere,
            "question": question,
            "options": options,
            "bonne_reponse": bonne,
            "explication": explication,
            "source_document": source,
            "source_path": doc["chemin"],
            "source_excerpt": extrait,
            "source_type": doc["type"]
        })

    if not questions_valides:
        raise ValueError(
            "Gemini n'a produit aucune question avec une citation "
            "vérifiable. Vérifie le contenu des PDF et leur classement."
        )

    return questions_valides[:TAILLE_LOT], len(documents), erreurs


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
            "source_type": q["source_type"]
        }
        try:
            db.table("questions").insert(ligne).execute()
            enregistrees += 1
        except Exception as e:
            if "duplicate" in str(e).lower() or "23505" in str(e):
                doublons += 1
            else:
                raise
    return enregistrees, doublons


def recuperer_questions(matiere, nombre):
    db = get_db()
    resultat = (
        db.table("questions")
        .select("*")
        .eq("matiere", matiere)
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
        st.caption(
            f"{len(docs_gen)} document(s) classé(s) pour cette matière. "
            f"Un lot contient jusqu'à {TAILLE_LOT} questions."
        )
        if st.button(
            "Générer jusqu'à 5 questions",
            use_container_width=True
        ):
            try:
                with st.spinner(
                    "Lecture des documents et génération des questions..."
                ):
                    questions, nb_docs, erreurs_pdf = (
                        generer_lot_depuis_documents(mat_gen)
                    )
                    nb_nouvelles, nb_doublons = enregistrer_questions(questions)
                st.success(
                    f"{nb_nouvelles} nouvelle(s) question(s) enregistrée(s)."
                )
                st.info(
                    f"{len(questions)} question(s) générée(s), "
                    f"{nb_doublons} doublon(s) ignoré(s), "
                    f"{nb_docs} document(s) lu(s)."
                )
                st.warning(
                    "Les questions générées doivent être contrôlées "
                    "par l'administrateur avant d'être considérées comme fiables."
                )
                for erreur in erreurs_pdf:
                    st.warning(erreur)
            except Exception as e:
                st.error(str(e))

        st.divider()
        st.subheader("4. État de la banque")
        try:
            stats = compter_questions()
            for nom_matiere, total in stats.items():
                st.write(f"{nom_matiere} : **{total}** question(s)")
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
                "source": q.get("source_document", "")
            })

    total = len(questions)
    pourcentage = round((bonnes / total) * 100, 2) if total else 0

    st.subheader("📊 Résultat de l'examen")
    st.metric("Votre note", f"{bonnes} / {total}")
    st.progress(pourcentage / 100)
    st.write(f"**Taux de réussite : {pourcentage} %**")
    st.write(f"Bonnes réponses : {bonnes}")
    st.write(f"Mauvaises réponses ou questions non répondues : {len(erreurs)}")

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
