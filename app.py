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


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

st.set_page_config(
    page_title="PrépaConcours IA",
    page_icon="🎓",
    layout="wide"
)

MODEL = "gemini-3.8-flash"
BUCKET = "documents-concours"
TAILLE_LOT = 20
MAX_PDF = 8
MAX_CARACTERES_PAR_PDF = 12000

MATIERES = [
    "Culture générale",
    "Histoire",
    "Géographie",
    "Français",
    "Mathématiques",
    "Sciences",
    "Institutions",
    "Économie",
    "Droit",
    "Informatique"
]

NOMBRES = [5, 10, 15, 20, 30, 40, 50]


# --------------------------------------------------
# CONNEXIONS
# --------------------------------------------------

@st.cache_resource
def get_gemini():
    return genai.Client(
        api_key=st.secrets["GEMINI_API_KEY"]
    )


@st.cache_resource
def get_storage_client():
    # Clé anon : les règles Storage existantes autorisent la lecture
    # du bucket documents-concours.
    return create_client(
        st.secrets["SUPABASE_URL"],
        st.secrets["SUPABASE_KEY"]
    )


@st.cache_resource
def get_db():
    # Clé service_role utilisée uniquement côté serveur Streamlit.
    # Ne jamais la mettre dans GitHub ni l'afficher dans l'interface.
    return create_client(
        st.secrets["SUPABASE_URL"],
        st.secrets["SUPABASE_SERVICE_KEY"]
    )


# --------------------------------------------------
# OUTILS
# --------------------------------------------------

def normaliser_texte(texte):
    texte = texte.lower()
    texte = re.sub(r"\s+", " ", texte)
    return texte.strip()


def appeler_gemini(prompt):
    """Appelle Gemini avec trois tentatives pour les erreurs temporaires."""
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
                    max_output_tokens=16000
                )
            )

            if not response.text:
                raise ValueError("Gemini a retourné une réponse vide.")

            return json.loads(response.text)

        except Exception as e:
            derniere_erreur = e
            message = str(e).lower()

            temporaire = any(
                terme in message
                for terme in [
                    "503", "unavailable", "high demand",
                    "429", "resource_exhausted",
                    "500", "502", "504",
                    "internal server error"
                ]
            )

            if not temporaire or tentative == 2:
                raise RuntimeError(
                    f"Impossible d'obtenir une réponse de Gemini : {derniere_erreur}"
                )

            attente = 2 ** (tentative + 1)
            st.warning(
                f"Gemini est momentanément indisponible. "
                f"Nouvelle tentative dans {attente} secondes..."
            )
            time.sleep(attente)

    raise RuntimeError(str(derniere_erreur))


# --------------------------------------------------
# LECTURE AUTOMATIQUE DES PDF DANS SUPABASE STORAGE
# --------------------------------------------------

def lire_pdf_supabase():
    storage = get_storage_client()
    fichiers = storage.storage.from_(BUCKET).list()

    documents = []
    erreurs = []

    for fichier in fichiers:
        nom = fichier.get("name", "")

        if not nom or not nom.lower().endswith(".pdf"):
            continue

        try:
            contenu = storage.storage.from_(BUCKET).download(nom)
            lecteur = PdfReader(io.BytesIO(contenu))

            morceaux = []
            for page in lecteur.pages:
                texte_page = page.extract_text() or ""
                if texte_page.strip():
                    morceaux.append(texte_page)

            texte = "\n".join(morceaux)
            texte = texte[:MAX_CARACTERES_PAR_PDF]

            if len(texte.strip()) < 100:
                erreurs.append(
                    f"{nom} : aucun texte exploitable. "
                    "Le PDF est peut-être un scan ou une image."
                )
                continue

            documents.append({
                "nom": nom,
                "chemin": nom,
                "texte": texte
            })

        except Exception as e:
            erreurs.append(f"{nom} : {e}")

        if len(documents) >= MAX_PDF:
            break

    return documents, erreurs


# --------------------------------------------------
# GENERATION DE QUESTIONS A PARTIR DES PDF
# --------------------------------------------------

def generer_lot_depuis_pdf(matiere):
    documents, erreurs = lire_pdf_supabase()

    if not documents:
        detail = "\n".join(erreurs) if erreurs else (
            "Aucun fichier PDF n'a été trouvé dans le bucket."
        )
        raise ValueError(
            "Aucun document PDF contenant du texte exploitable. " + detail
        )

    contexte = ""
    documents_par_nom = {}

    for doc in documents:
        documents_par_nom[doc["nom"]] = doc

        contexte += (
            f"\n\n===== DOCUMENT : {doc['nom']} =====\n"
            f"{doc['texte']}\n"
        )

    prompt = f"""
Tu es un spécialiste de la préparation aux concours directs
de la fonction publique du Burkina Faso.

MISSION :
Produire exactement {TAILLE_LOT} questions QCM pour la matière :
{matiere}

SOURCES AUTORISEES :
Tu dois utiliser EXCLUSIVEMENT les extraits des PDF ci-dessous.
Ne complète pas avec tes connaissances générales.
Si les documents ne contiennent pas assez d'informations fiables
pour produire 20 questions distinctes, indique status = "insufficient".

REGLES :
- Questions précises et utiles aux concours.
- Une seule bonne réponse par question.
- Exactement quatre propositions différentes.
- Pas de répétition.
- Chaque question doit être réellement justifiée par un passage source.
- source_document doit être exactement le nom d'un document fourni.
- source_excerpt doit être une courte citation exacte du document
  qui justifie la réponse.
- Ne fabrique jamais de citation.
- Les explications doivent rester fidèles au passage source.

DOCUMENTS :
{contexte}

FORMAT JSON STRICT :
{{
  "status": "ok",
  "questions": [
    {{
      "question": "Question",
      "options": ["A", "B", "C", "D"],
      "bonne_reponse": "Texte exact de la bonne proposition",
      "explication": "Explication fondée sur le document",
      "source_document": "Nom exact du PDF",
      "source_excerpt": "Courte citation exacte du PDF"
    }}
  ]
}}

Si les sources ne suffisent pas :
{{
  "status": "insufficient",
  "questions": []
}}

Retourne uniquement le JSON.
"""

    resultat = appeler_gemini(prompt)

    if resultat.get("status") != "ok":
        raise ValueError(
            "Les PDF disponibles ne contiennent pas assez de matière "
            f"exploitable pour générer {TAILLE_LOT} questions de {matiere}. "
            "Ajoute d'autres documents pour cette matière."
        )

    questions_valides = []

    for q in resultat.get("questions", []):
        question = str(q.get("question", "")).strip()
        options = q.get("options", [])
        bonne_reponse = str(q.get("bonne_reponse", "")).strip()
        explication = str(q.get("explication", "")).strip()
        source_document = str(q.get("source_document", "")).strip()
        source_excerpt = str(q.get("source_excerpt", "")).strip()

        if not question or not isinstance(options, list) or len(options) != 4:
            continue

        options = [str(option).strip() for option in options]

        if len(set(options)) != 4:
            continue

        if bonne_reponse not in options or not explication:
            continue

        if source_document not in documents_par_nom or not source_excerpt:
            continue

        texte_source = normaliser_texte(
            documents_par_nom[source_document]["texte"]
        )
        citation = normaliser_texte(source_excerpt)

        # Vérification minimale : la citation doit réellement se trouver
        # dans le texte extrait du PDF.
        if citation not in texte_source:
            continue

        questions_valides.append({
            "matiere": matiere,
            "question": question,
            "options": options,
            "bonne_reponse": bonne_reponse,
            "explication": explication,
            "source_document": source_document,
            "source_path": documents_par_nom[source_document]["chemin"],
            "source_excerpt": source_excerpt,
            "source_type": "pdf"
        })

    if len(questions_valides) < TAILLE_LOT:
        raise ValueError(
            f"Gemini a fourni {len(questions_valides)} questions "
            f"avec une source vérifiable sur {TAILLE_LOT} demandées. "
            "Le lot n'a pas été enregistré. Essaie avec des PDF plus "
            "pertinents ou mieux numérisés."
        )

    return questions_valides[:TAILLE_LOT], len(documents), erreurs


# --------------------------------------------------
# ENREGISTREMENT PERMANENT DANS SUPABASE
# --------------------------------------------------

def enregistrer_questions(questions):
    db = get_db()
    enregistrees = 0
    doublons = 0

    for q in questions:
        contenu = (
            q["matiere"].lower()
            + "|"
            + normaliser_texte(q["question"])
        )

        empreinte = hashlib.sha256(
            contenu.encode("utf-8")
        ).hexdigest()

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
            # Une question déjà présente possède le même hash.
            if "duplicate" in str(e).lower() or "23505" in str(e):
                doublons += 1
            else:
                raise

    return enregistrees, doublons


# --------------------------------------------------
# RECUPERATION DE LA BANQUE POUR LES EXAMENS
# --------------------------------------------------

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


# --------------------------------------------------
# INITIALISATION DE LA SESSION
# --------------------------------------------------

if "exam_questions" not in st.session_state:
    st.session_state.exam_questions = []

if "exam_started" not in st.session_state:
    st.session_state.exam_started = False

if "exam_finished" not in st.session_state:
    st.session_state.exam_finished = False

if "exam_answers" not in st.session_state:
    st.session_state.exam_answers = {}


# --------------------------------------------------
# INTERFACE
# --------------------------------------------------

st.title("🎓 PrépaConcours IA")

st.write(
    "Prépare-toi aux concours directs du Burkina Faso "
    "avec des questions issues de ta bibliothèque documentaire."
)

st.divider()


# --------------------------------------------------
# ESPACE ADMINISTRATEUR
# --------------------------------------------------

with st.sidebar:
    st.header("Administration")

    mot_de_passe = st.text_input(
        "Mot de passe administrateur",
        type="password"
    )

    try:
        admin_autorise = (
            mot_de_passe
            and mot_de_passe == st.secrets["ADMIN_PASSWORD"]
        )
    except Exception:
        admin_autorise = False

    if admin_autorise:
        st.success("Accès administrateur autorisé.")

        matiere_admin = st.selectbox(
            "Matière à enrichir",
            MATIERES,
            key="matiere_admin"
        )

        st.caption(
            f"Un lot de {TAILLE_LOT} questions sera généré "
            "à partir des PDF disponibles."
        )

        if st.button(
            "Générer 20 questions depuis les PDF",
            use_container_width=True
        ):
            try:
                with st.spinner(
                    "Lecture des PDF et génération du lot..."
                ):
                    questions, nb_docs, erreurs_pdf = (
                        generer_lot_depuis_pdf(matiere_admin)
                    )

                    nb_enregistrees, nb_doublons = (
                        enregistrer_questions(questions)
                    )

                st.success(
                    f"Traitement terminé : {nb_enregistrees} "
                    f"nouvelles questions enregistrées."
                )

                st.info(
                    f"{nb_docs} PDF exploités. "
                    f"{nb_doublons} doublons ignorés."
                )

                for erreur in erreurs_pdf:
                    st.warning(erreur)

            except Exception as e:
                st.error(str(e))

    elif mot_de_passe:
        st.error("Mot de passe incorrect.")


# --------------------------------------------------
# CHOIX ET LANCEMENT DE L'EXAMEN
# --------------------------------------------------

if not st.session_state.exam_started:

    st.subheader("Créer un examen")

    matiere = st.selectbox(
        "Choisir la matière",
        MATIERES
    )

    nombre = st.selectbox(
        "Nombre de questions",
        NOMBRES,
        index=1
    )

    st.caption(
        "Les examens utilisent les questions déjà enregistrées. "
        "Aucun PDF ne doit être choisi par le candidat."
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


# --------------------------------------------------
# EXAMEN EN COURS
# --------------------------------------------------

elif (
    st.session_state.exam_started
    and not st.session_state.exam_finished
):

    questions = st.session_state.exam_questions

    st.subheader("📝 Examen en cours")

    st.write(f"**Matière :** {questions[0]['matiere']}")
    st.write(f"**Nombre de questions :** {len(questions)}")

    st.info(
        "Les bonnes réponses et les explications "
        "seront affichées après la validation."
    )

    with st.form("formulaire_examen"):

        reponses_temp = {}

        for i, q in enumerate(questions):
            st.markdown(
                f"**Question {i + 1} :** {q['question']}"
            )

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


# --------------------------------------------------
# RESULTATS ET CORRECTIONS
# --------------------------------------------------

elif st.session_state.exam_finished:

    questions = st.session_state.exam_questions
    bonnes_reponses = 0
    erreurs = []

    for i, q in enumerate(questions):
        reponse_utilisateur = st.session_state.exam_answers.get(i)

        if reponse_utilisateur == q["bonne_reponse"]:
            bonnes_reponses += 1
        else:
            erreurs.append({
                "numero": i + 1,
                "question": q["question"],
                "reponse_utilisateur": reponse_utilisateur,
                "bonne_reponse": q["bonne_reponse"],
                "explication": q["explication"],
                "source_document": q.get("source_document", "")
            })

    total = len(questions)
    pourcentage = round((bonnes_reponses / total) * 100, 2)

    st.subheader("📊 Résultat de l'examen")

    st.metric(
        "Votre note",
        f"{bonnes_reponses} / {total}"
    )

    st.progress(pourcentage / 100)

    st.write(f"**Taux de réussite : {pourcentage} %**")
    st.write(f"Bonnes réponses : {bonnes_reponses}")
    st.write(
        f"Mauvaises réponses ou questions non répondues : "
        f"{len(erreurs)}"
    )

    st.divider()

    if not erreurs:
        st.success(
            "Excellent ! Toutes les réponses sont correctes."
        )
    else:
        st.subheader("❌ Questions à revoir")

        for erreur in erreurs:
            st.markdown(
                f"**Question {erreur['numero']} :** "
                f"{erreur['question']}"
            )

            if erreur["reponse_utilisateur"] is None:
                st.write("Votre réponse : Non répondu")
            else:
                st.write(
                    f"Votre réponse : {erreur['reponse_utilisateur']}"
                )

            st.success(
                f"Bonne réponse : {erreur['bonne_reponse']}"
            )

            st.info(
                f"Explication : {erreur['explication']}"
            )

            if erreur["source_document"]:
                st.caption(
                    f"Document source : {erreur['source_document']}"
                )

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
