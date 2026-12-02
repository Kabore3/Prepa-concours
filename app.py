
import streamlit as st
import random
import uuid
from supabase import create_client

# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

st.set_page_config(
    page_title="PrépaConcours IA",
    page_icon="🎓",
    layout="wide"
)

# --------------------------------------------------
# CONNEXION SUPABASE
# --------------------------------------------------

try:
    supabase = create_client(
        st.secrets["SUPABASE_URL"],
        st.secrets["SUPABASE_KEY"]
    )
    supabase_ok = True

except Exception as e:
    supabase_ok = False
    supabase = None
    st.error(f"Connexion Supabase impossible : {e}")


# --------------------------------------------------
# BANQUE DE QUESTIONS
# --------------------------------------------------

QUESTIONS = [
    {
        "matiere": "Histoire",
        "question": "En quelle année la Haute-Volta a-t-elle accédé à l'indépendance ?",
        "options": ["1958", "1960", "1962", "1965"],
        "answer": "1960",
        "explanation": "La Haute-Volta a accédé à l'indépendance le 5 août 1960.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Géographie",
        "question": "Quel est le plus long fleuve d'Afrique ?",
        "options": ["Le Congo", "Le Niger", "Le Nil", "Le Sénégal"],
        "answer": "Le Nil",
        "explanation": "Le Nil est généralement considéré comme le plus long fleuve d'Afrique.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Français",
        "question": "Quel est le pluriel de « cheval » ?",
        "options": ["Chevals", "Chevaux", "Chevaus", "Chevales"],
        "answer": "Chevaux",
        "explanation": "Le pluriel de cheval est chevaux.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Institutions",
        "question": "Que signifie le sigle ONU ?",
        "options": [
            "Organisation nationale unifiée",
            "Organisation des Nations unies",
            "Office des nations universelles",
            "Organisation nouvelle universelle"
        ],
        "answer": "Organisation des Nations unies",
        "explanation": "ONU signifie Organisation des Nations unies.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Sciences",
        "question": "Quelle est la formule chimique de l'eau ?",
        "options": ["CO2", "O2", "H2O", "NaCl"],
        "answer": "H2O",
        "explanation": "Une molécule d'eau contient deux atomes d'hydrogène et un atome d'oxygène.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Mathématiques",
        "question": "Combien font 15 % de 200 ?",
        "options": ["15", "20", "30", "35"],
        "answer": "30",
        "explanation": "15 × 200 / 100 = 30.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Histoire",
        "question": "En quelle année a débuté la Première Guerre mondiale ?",
        "options": ["1912", "1914", "1916", "1918"],
        "answer": "1914",
        "explanation": "La Première Guerre mondiale a débuté en 1914.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Français",
        "question": "Quelle est la nature grammaticale du mot « rapidement » ?",
        "options": ["Adjectif", "Nom", "Adverbe", "Préposition"],
        "answer": "Adverbe",
        "explanation": "Rapidement est un adverbe de manière.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Géographie",
        "question": "Quel est le plus grand océan du monde ?",
        "options": ["Atlantique", "Indien", "Arctique", "Pacifique"],
        "answer": "Pacifique",
        "explanation": "L'océan Pacifique est le plus vaste océan de la planète.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Institutions",
        "question": "Où se trouve le siège de l'Union africaine ?",
        "options": ["Nairobi", "Addis-Abeba", "Dakar", "Abuja"],
        "answer": "Addis-Abeba",
        "explanation": "Le siège de l'Union africaine se trouve à Addis-Abeba, en Éthiopie.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Sciences",
        "question": "Quelle planète est surnommée la planète rouge ?",
        "options": ["Vénus", "Jupiter", "Mars", "Mercure"],
        "answer": "Mars",
        "explanation": "Mars est surnommée la planète rouge en raison de la couleur de sa surface.",
        "source": "Question de démonstration"
    },
    {
        "matiere": "Mathématiques",
        "question": "Combien vaut 12 au carré ?",
        "options": ["124", "132", "144", "154"],
        "answer": "144",
        "explanation": "12 × 12 = 144.",
        "source": "Question de démonstration"
    }
]


# --------------------------------------------------
# TITRE
# --------------------------------------------------

st.title("🎓 PrépaConcours IA")
st.caption("Préparation aux concours directs du Burkina Faso")


# --------------------------------------------------
# ETAT DE L'APPLICATION
# --------------------------------------------------

if "exam" not in st.session_state:
    st.session_state.exam = None

if "submitted" not in st.session_state:
    st.session_state.submitted = False


# --------------------------------------------------
# ACCUEIL ET BIBLIOTHEQUE
# --------------------------------------------------

if st.session_state.exam is None:

    st.markdown("### 📚 Bibliothèque documentaire")

    if supabase_ok:

        fichiers = st.file_uploader(
            "Ajouter des documents PDF",
            type=["pdf"],
            accept_multiple_files=True
        )

        if st.button(
            "☁️ Enregistrer les documents",
            use_container_width=True,
            disabled=not fichiers
        ):

            progression = st.progress(0)

            total_fichiers = len(fichiers)
            enregistres = 0

            for index, fichier in enumerate(fichiers):

                nom_unique = (
                    uuid.uuid4().hex + "_" + fichier.name
                )

                try:

                    supabase.storage.from_(
                        "documents-concours"
                    ).upload(
                        path=nom_unique,
                        file=fichier.getvalue(),
                        file_options={
                            "content-type": "application/pdf"
                        }
                    )

                    enregistres += 1

                    st.success(
                        f"✅ {fichier.name} enregistré"
                    )

                except Exception as erreur:

                    st.error(
                        f"Erreur pour {fichier.name} : {erreur}"
                    )

                progression.progress(
                    (index + 1) / total_fichiers
                )

            st.info(
                f"{enregistres} document(s) sur "
                f"{total_fichiers} enregistré(s)."
            )

        st.divider()

        st.markdown("#### 📂 Mes documents enregistrés")

        try:

            documents = supabase.storage.from_(
                "documents-concours"
            ).list()

            documents_pdf = [
                doc for doc in documents
                if doc.get("name", "").lower().endswith(".pdf")
            ]

            if documents_pdf:

                st.caption(
                    f"{len(documents_pdf)} document(s) dans la bibliothèque"
                )

                for document in documents_pdf:

                    nom = document.get("name", "")

                    nom_affiche = nom.split("_", 1)[-1]

                    st.write(f"📄 {nom_affiche}")

            else:

                st.info(
                    "Aucun document enregistré pour le moment."
                )

        except Exception as erreur:

            st.error(
                f"Impossible de charger les documents : {erreur}"
            )

    else:

        st.warning(
            "La connexion à Supabase est indisponible. "
            "Vérifie les Secrets de Streamlit."
        )

    st.divider()

    st.markdown("### Bienvenue dans ton espace de préparation")

    st.info(
        "Entraîne-toi avec des questions mélangées, "
        "comme dans un véritable concours."
    )

    matieres = ["Toutes les matières"] + sorted(
        set(q["matiere"] for q in QUESTIONS)
    )

    matiere = st.selectbox(
        "Choisir les matières",
        matieres
    )

    nombre = st.selectbox(
        "Nombre de questions",
        [5, 10]
    )

    if st.button(
        "🚀 Commencer l'examen",
        use_container_width=True
    ):

        banque = QUESTIONS.copy()

        if matiere != "Toutes les matières":

            banque = [
                q for q in banque
                if q["matiere"] == matiere
            ]

        nombre_reel = min(nombre, len(banque))

        st.session_state.exam = random.sample(
            banque,
            nombre_reel
        )

        st.session_state.submitted = False

        for i in range(100):
            st.session_state.pop(f"answer_{i}", None)

        st.rerun()


# --------------------------------------------------
# EXAMEN
# --------------------------------------------------

else:

    exam = st.session_state.exam

    if not st.session_state.submitted:

        st.subheader("📝 Épreuve de concours")

        st.write(
            f"Nombre de questions : {len(exam)}"
        )

        st.warning(
            "Les corrections seront affichées uniquement "
            "après la soumission."
        )

        with st.form("exam_form"):

            for i, q in enumerate(exam):

                st.markdown(
                    f"**Question {i + 1}**"
                )

                st.write(q["question"])

                st.radio(
                    "Réponses",
                    q["options"],
                    index=None,
                    key=f"answer_{i}",
                    label_visibility="collapsed"
                )

                st.divider()

            envoyer = st.form_submit_button(
                "📩 Soumettre ma copie",
                use_container_width=True
            )

        if envoyer:

            st.session_state.submitted = True

            st.rerun()


    # --------------------------------------------------
    # CORRECTION FINALE
    # --------------------------------------------------

    else:

        bonnes = 0
        erreurs = []

        for i, q in enumerate(exam):

            reponse = st.session_state.get(
                f"answer_{i}"
            )

            if reponse == q["answer"]:

                bonnes += 1

            else:

                erreurs.append(
                    (i, q, reponse)
                )

        total = len(exam)

        note = (bonnes / total) * 20

        st.subheader("📊 Résultats de ton examen")

        st.metric(
            "Note finale sur 20",
            f"{note:.2f}/20"
        )

        col1, col2 = st.columns(2)

        col1.metric(
            "Bonnes réponses",
            f"{bonnes}/{total}"
        )

        col2.metric(
            "Erreurs",
            f"{len(erreurs)}/{total}"
        )

        st.divider()

        st.subheader("📚 Révision des erreurs")

        if erreurs:

            st.write(
                f"Tu as {len(erreurs)} question(s) à revoir."
            )

            for i, q, reponse in erreurs:

                st.markdown(
                    f"### Question {i + 1} — {q['matiere']}"
                )

                st.write(q["question"])

                st.error(
                    f"Ta réponse : {reponse or 'Aucune réponse'}"
                )

                st.success(
                    f"Bonne réponse : {q['answer']}"
                )

                st.write(
                    f"**Explication :** {q['explanation']}"
                )

                st.caption(
                    f"Source : {q['source']}"
                )

                st.divider()

        else:

            st.success(
                "Félicitations ! Tu as répondu correctement "
                "à toutes les questions."
            )

        if st.button(
            "🔄 Nouvel examen",
            use_container_width=True
        ):

            st.session_state.exam = None
            st.session_state.submitted = False

            for i in range(100):
                st.session_state.pop(f"answer_{i}", None)

            st.rerun()
