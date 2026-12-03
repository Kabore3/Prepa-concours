
import streamlit as st
import random
import json
import re
import hashlib
import time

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
def get_supabase():
    return create_client(
        st.secrets["SUPABASE_URL"],
        st.secrets["SUPABASE_KEY"]
    )


# --------------------------------------------------
# GENERATION DES QUESTIONS
# --------------------------------------------------


def generer_questions(matiere, nombre):

    client = get_gemini()

    prompt = f"""
Tu es un concepteur professionnel de sujets de concours
de la fonction publique du Burkina Faso.

Génère exactement {nombre} questions de QCM en :
{matiere}

CONTEXTE :
- Concours directs de la fonction publique du Burkina Faso.
- Niveau adapté aux candidats aux concours administratifs.
- Privilégie les connaissances utiles aux concours burkinabè.
- Questions précises, sérieuses et sans ambiguïté.
- Mélange les différents thèmes de la matière.
- Ne répète aucune question.
- Ne crée pas de questions fantaisistes.
- Ne donne aucune information dont tu n'es pas raisonnablement sûr.

FORMAT OBLIGATOIRE :
Chaque question doit avoir exactement quatre propositions.
Une seule proposition doit être correcte.

Retourne uniquement un JSON valide sous cette forme :

{{
  "questions": [
    {{
      "question": "Texte de la question",
      "options": [
        "Proposition A",
        "Proposition B",
        "Proposition C",
        "Proposition D"
      ],
      "bonne_reponse": "Proposition correcte",
      "explication": "Explication claire de la réponse"
    }}
  ]
}}

Ne mets aucun texte avant ou après le JSON.
"""

    response = None
    derniere_erreur = None

    # 3 tentatives en cas de surcharge temporaire
    for tentative in range(3):

        try:

            response = client.models.generate_content(
                model=MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.3,
                    max_output_tokens=16000
                )
            )

            break

        except Exception as e:

            derniere_erreur = e
            erreur = str(e).lower()

            erreur_temporaire = any(
                terme in erreur
                for terme in [
                    "503",
                    "unavailable",
                    "high demand",
                    "429",
                    "resource_exhausted",
                    "500",
                    "502",
                    "504",
                    "internal server error"
                ]
            )

            if not erreur_temporaire:
                raise

            if tentative < 2:

                attente = 2 ** (tentative + 1)

                st.warning(
                    f"Gemini est temporairement surchargé. "
                    f"Nouvelle tentative dans {attente} secondes..."
                )

                time.sleep(attente)

            else:

                raise RuntimeError(
                    "Gemini reste indisponible après 3 tentatives. "
                    "Attends quelques minutes avant de réessayer. "
                    f"Détail : {derniere_erreur}"
                )

    if response is None or not response.text:
        raise ValueError(
            "Gemini n'a retourné aucune réponse."
        )

    resultat = json.loads(response.text)
    questions_brutes = resultat.get("questions", [])

    questions_valides = []

    for q in questions_brutes:

        question = str(q.get("question", "")).strip()
        options = q.get("options", [])

        bonne_reponse = str(
            q.get("bonne_reponse", "")
        ).strip()

        explication = str(
            q.get("explication", "")
        ).strip()

        if not question:
            continue

        if not isinstance(options, list) or len(options) != 4:
            continue

        options = [
            str(option).strip()
            for option in options
        ]

        if len(set(options)) != 4:
            continue

        if bonne_reponse not in options:
            continue

        if not explication:
            continue

        questions_valides.append({
            "matiere": matiere,
            "question": question,
            "options": options,
            "bonne_reponse": bonne_reponse,
            "explication": explication
        })

    if len(questions_valides) != nombre:
        raise ValueError(
            f"Gemini a produit {len(questions_valides)} "
            f"questions valides sur {nombre} demandées. "
            "Relance la génération."
        )

    return questions_valides



# --------------------------------------------------
# ENREGISTREMENT DANS SUPABASE
# --------------------------------------------------

def enregistrer_questions(questions):

    db = get_supabase()
    enregistrees = 0

    for q in questions:

        contenu = (
            q["matiere"].lower()
            + "|"
            + q["question"].strip().lower()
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
            "question_hash": empreinte
        }

        try:
            db.table("questions").insert(ligne).execute()
            enregistrees += 1

        except Exception:
            # Une question déjà enregistrée peut être ignorée.
            # Les questions restent utilisables pour l'examen.
            pass

    return enregistrees


# --------------------------------------------------
# INITIALISATION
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
# TITRE
# --------------------------------------------------

st.title("🎓 PrépaConcours IA")

st.write(
    "Prépare-toi aux concours directs du Burkina Faso "
    "avec des examens générés par intelligence artificielle."
)

st.divider()


# --------------------------------------------------
# ACCUEIL : CHOIX DE LA MATIERE ET DU NOMBRE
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
        "Les questions sont générées automatiquement. "
        "Aucun document n'est nécessaire."
    )

    if st.button(
        "✨ Générer l'examen",
        type="primary",
        use_container_width=True
    ):

        try:

            with st.spinner(
                f"Gemini prépare {nombre} questions de {matiere}..."
            ):

                questions = generer_questions(
                    matiere,
                    nombre
                )

                enregistrer_questions(questions)

                random.shuffle(questions)

                st.session_state.exam_questions = questions
                st.session_state.exam_answers = {}
                st.session_state.exam_finished = False
                st.session_state.exam_started = True

            st.rerun()

        except Exception as e:

            st.error(
                "La génération a échoué. "
                "Vérifie la connexion Gemini et réessaie."
            )

            st.code(str(e))


# --------------------------------------------------
# EXAMEN
# --------------------------------------------------

elif (
    st.session_state.exam_started
    and not st.session_state.exam_finished
):

    questions = st.session_state.exam_questions

    st.subheader("📝 Examen en cours")

    st.write(
        f"**Matière :** {questions[0]['matiere']}"
    )

    st.write(
        f"**Nombre de questions :** {len(questions)}"
    )

    st.info(
        "Les bonnes réponses ne seront affichées "
        "qu'après la validation de l'examen."
    )

    with st.form("formulaire_examen"):

        for i, q in enumerate(questions):

            st.markdown(
                f"**Question {i + 1} :** {q['question']}"
            )

            reponse = st.radio(
                "Choisis une réponse :",
                q["options"],
                index=None,
                key=f"reponse_{i}",
                label_visibility="collapsed"
            )

            st.session_state.exam_answers[i] = reponse

            st.divider()

        validation = st.form_submit_button(
            "Valider mon examen",
            type="primary",
            use_container_width=True
        )

    if validation:

        st.session_state.exam_finished = True
        st.rerun()


# --------------------------------------------------
# CORRECTION ET RESULTATS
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
                "explication": q["explication"]
            })

    total = len(questions)

    pourcentage = round(
        (bonnes_reponses / total) * 100,
        2
    )

    st.subheader("📊 Résultat de l'examen")

    st.metric(
        "Votre note",
        f"{bonnes_reponses} / {total}"
    )

    st.progress(pourcentage / 100)

    st.write(
        f"**Taux de réussite : {pourcentage} %**"
    )

    st.write(
        f"Bonnes réponses : {bonnes_reponses}"
    )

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
