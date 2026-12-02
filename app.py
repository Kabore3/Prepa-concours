
import streamlit as st
import random
from pypdf import PdfReader
st.set_page_config(
    page_title="PrépaConcours IA",
    page_icon="🎓",
    layout="wide"
)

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

st.title("🎓 PrépaConcours IA")
st.caption("Préparation aux concours directs du Burkina Faso")

if "exam" not in st.session_state:
    st.session_state.exam = None

if "submitted" not in st.session_state:
    st.session_state.submitted = False


# ACCUEIL
if st.session_state.exam is None:
    # IMPORTATION DES DOCUMENTS PDF
    st.markdown("### 📚 Bibliothèque de documents")

    pdf_file = st.file_uploader(
        "Importer un cours, une annale ou un exercice (PDF)",
        type=["pdf"]
    )

    if pdf_file is not None:

        try:
            lecteur = PdfReader(pdf_file)

            texte = ""

            for page in lecteur.pages:
                contenu = page.extract_text()

                if contenu:
                    texte += contenu + "\n"

            st.success(
                f"Document chargé : {len(lecteur.pages)} page(s)"
            )

            if texte.strip():

                st.write("Aperçu du texte extrait :")

                st.text_area(
                    "Contenu du document",
                    texte[:10000],
                    height=300
                )

                st.caption(
                    "Le texte est extrait. "
                    "La création automatique des QCM viendra ensuite."
                )

            else:

                st.warning(
                    "Aucun texte détecté. "
                    "Ce PDF est peut-être constitué de pages scannées."
                )

        except Exception as erreur:

            st.error(f"Erreur de lecture du PDF : {erreur}")
    st.markdown("### Bienvenue dans ton espace de préparation")

    st.info(
        "Entraîne-toi avec des questions mélangées, "
        "comme dans un véritable concours."
    )

    matieres = ["Toutes les matières"] + sorted(
        set(q["matiere"] for q in QUESTIONS)
    )

    matiere = st.selectbox("Choisir les matières", matieres)

    nombre = st.selectbox("Nombre de questions", [5, 10])

    if st.button("🚀 Commencer l'examen", use_container_width=True):

        banque = QUESTIONS.copy()

        if matiere != "Toutes les matières":
            banque = [
                q for q in banque
                if q["matiere"] == matiere
            ]

        nombre_reel = min(nombre, len(banque))

        st.session_state.exam = random.sample(
            banque, nombre_reel
        )

        st.session_state.submitted = False

        for i in range(100):
            st.session_state.pop(f"answer_{i}", None)

        st.rerun()


# EXAMEN
else:

    exam = st.session_state.exam

    if not st.session_state.submitted:

        st.subheader("📝 Épreuve de concours")

        st.write(f"Nombre de questions : {len(exam)}")

        st.warning(
            "Les corrections seront affichées uniquement "
            "après la soumission."
        )

        with st.form("exam_form"):

            for i, q in enumerate(exam):

                st.markdown(f"**Question {i + 1}**")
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


    # CORRECTION FINALE
    else:

        bonnes = 0
        erreurs = []

        for i, q in enumerate(exam):

            reponse = st.session_state.get(f"answer_{i}")

            if reponse == q["answer"]:
                bonnes += 1
            else:
                erreurs.append((i, q, reponse))

        total = len(exam)
        note = (bonnes / total) * 20

        st.subheader("📊 Résultats de ton examen")

        st.metric("Note finale sur 20", f"{note:.2f}/20")

        col1, col2 = st.columns(2)

        col1.metric("Bonnes réponses", f"{bonnes}/{total}")
        col2.metric("Erreurs", f"{len(erreurs)}/{total}")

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

                st.caption(f"Source : {q['source']}")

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
