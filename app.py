import streamlit as st
import random
import json
import hashlib
import time
import io
import re
import html
import unicodedata
from difflib import SequenceMatcher
from html.parser import HTMLParser
from urllib.request import Request, urlopen
from urllib.parse import urljoin, urlparse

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


class ErreurGeminiArret(RuntimeError):
    """Erreur qui impose l'arrêt des lots pour éviter des appels inutiles."""


def appeler_gemini(prompt):
    client = get_gemini()
    derniere_erreur = None

    # Deux tentatives maximum pour les indisponibilités serveur (503, etc.).
    # Une erreur de quota (429) provoque un arrêt immédiat, sans nouvel essai.
    for tentative in range(2):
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

            quota_depasse = any(x in message for x in [
                "429", "resource_exhausted", "quota exceeded",
                "generate_requests_per_day", "requests per day limit"
            ])
            if quota_depasse:
                raise ErreurGeminiArret(
                    "Quota gratuit Gemini atteint (429). "
                    "L'importation est arrêtée immédiatement. "
                    "Attends le renouvellement du quota avant de réessayer."
                ) from e

            indisponible = any(x in message for x in [
                "503", "unavailable", "high demand",
                "500", "502", "504", "internal server error"
            ])
            if not indisponible:
                raise RuntimeError(f"Erreur Gemini : {e}") from e

            if tentative == 1:
                raise ErreurGeminiArret(
                    "Gemini reste indisponible (erreur serveur 503/5xx). "
                    "L'importation est arrêtée pour éviter de multiplier les appels."
                ) from e

            attente = 3
            st.warning(
                "Gemini est momentanément indisponible. "
                f"Une dernière tentative sera faite dans {attente} secondes..."
            )
            time.sleep(attente)

    raise ErreurGeminiArret(f"Gemini indisponible : {derniere_erreur}")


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


# ==================================================
# IMPORTATION DES COURS FASOEDUCATION (HTML)
# ==================================================

MOTS_PAGES_A_EXCLURE = (
    "exercice", "exercices", "quiz", "evaluation", "évaluation",
    "corrige", "corrigé", "solution", "solutions", "test", "activite",
    "activité", "entrainement", "entraînement"
)


def page_a_exclure(url):
    chemin = urlparse(url).path.lower()
    return any(mot in chemin for mot in MOTS_PAGES_A_EXCLURE)


class ExtracteurHTMLCours(HTMLParser):
    """Récupère le texte pédagogique et les liens de navigation d'une page."""
    BALISES_BLOC = {
        "p", "div", "section", "article", "h1", "h2", "h3", "h4",
        "h5", "h6", "li", "br", "tr", "td", "th", "blockquote"
    }
    CONTENEURS_A_IGNORER = (
        "exercise", "exercice", "quiz", "evaluation",
        "solution", "correction", "answer"
    )

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.morceaux = []
        self.liens = []
        self.ancre = None
        self.ignorance = 0
        self.pile_ignorance = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        # Certains attributs HTML peuvent être présents sans valeur (None).
        # On les normalise en chaînes pour éviter les erreurs .strip()/.lower().
        def attribut(nom):
            valeur = attrs.get(nom)
            return valeur if isinstance(valeur, str) else ""

        classes = (attribut("class") + " " + attribut("id")).lower()
        ignorer = tag in {"script", "style", "noscript", "svg", "iframe", "form"}
        ignorer = ignorer or any(m in classes for m in self.CONTENEURS_A_IGNORER)
        balises_vides = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
        if tag not in balises_vides:
            self.pile_ignorance.append(ignorer)
        if ignorer:
            self.ignorance += 1

        if tag == "a" and self.ignorance == 0:
            self.ancre = {
                "href": attribut("href"),
                "rel": attribut("rel"),
                "title": attribut("title"),
                "texte": []
            }
        elif tag == "img" and self.ancre is not None:
            alt = attribut("alt").strip()
            if alt:
                self.ancre["texte"].append(alt)

        if tag in self.BALISES_BLOC and self.ignorance == 0:
            self.morceaux.append("\n")

    def handle_endtag(self, tag):
        if tag == "a" and self.ancre is not None:
            texte = " ".join(self.ancre["texte"]).strip()
            self.liens.append({
                "href": self.ancre["href"],
                "rel": self.ancre["rel"],
                "title": self.ancre["title"],
                "texte": texte
            })
            self.ancre = None
        if tag in self.BALISES_BLOC and self.ignorance == 0:
            self.morceaux.append("\n")
        if self.pile_ignorance:
            etait_ignore = self.pile_ignorance.pop()
            if etait_ignore:
                self.ignorance = max(0, self.ignorance - 1)

    def handle_data(self, data):
        texte = html.unescape(data).strip()
        if not texte:
            return
        if self.ancre is not None:
            self.ancre["texte"].append(texte)
        if self.ignorance == 0:
            self.morceaux.append(texte + " ")


def telecharger_page_fasoeducation(url):
    requete = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; PrepaConcoursIA/1.0)",
            "Accept": "text/html,application/xhtml+xml"
        }
    )
    with urlopen(requete, timeout=20) as reponse:
        contenu = reponse.read()
        encodage = reponse.headers.get_content_charset() or "utf-8"
    return contenu.decode(encodage, errors="replace")


def nettoyer_texte_cours(texte):
    lignes = [re.sub(r"\s+", " ", x).strip() for x in texte.splitlines()]
    lignes = [x for x in lignes if x]
    # Retire les répétitions immédiates dues aux cadres de navigation.
    resultat = []
    precedent = ""
    for ligne in lignes:
        if ligne != precedent:
            resultat.append(ligne)
        precedent = ligne
    return "\n".join(resultat)


def extraire_cours_fasoeducation(url_depart, limite_pages=80):
    """Suit le bouton Suivant depuis le lien DÉMARRER fourni par l'administrateur."""
    url_depart = (url_depart or "").strip()
    parsed_depart = urlparse(url_depart)
    if parsed_depart.scheme not in ("http", "https") or not parsed_depart.netloc:
        raise ValueError("Saisis un lien HTTP(S) valide de FasoEducation.")
    if parsed_depart.netloc.lower() not in ("fasoeducation.bf", "www.fasoeducation.bf"):
        raise ValueError("Le lien doit provenir de fasoeducation.bf.")
    if page_a_exclure(url_depart):
        raise ValueError("Le lien fourni semble pointer vers un exercice, un quiz ou un corrigé. Utilise le lien DÉMARRER le cours.")

    url_courante = url_depart
    urls_vues = set()
    pages = []
    dossier_depart = parsed_depart.path.rsplit("/", 1)[0] + "/"
    hote_depart = parsed_depart.netloc.lower().removeprefix("www.")

    for numero in range(limite_pages):
        url_courante = url_courante.split("#", 1)[0]
        if url_courante in urls_vues:
            break
        urls_vues.add(url_courante)

        source = telecharger_page_fasoeducation(url_courante)
        parseur = ExtracteurHTMLCours()
        parseur.feed(source)
        texte = nettoyer_texte_cours("\n".join(parseur.morceaux))
        # Les exercices peuvent être traversés uniquement pour retrouver le bouton
        # Suivant, mais leur contenu n'est jamais ajouté au cours transmis à Gemini.
        if texte and not page_a_exclure(url_courante):
            pages.append(f"\n\n--- PAGE {len(pages) + 1} ---\n{texte}")

        liens_suivants = []
        for lien in parseur.liens:
            href = (lien.get("href") or "").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:")):
                continue
            destination = urljoin(url_courante, href).split("#", 1)[0]
            parsed_dest = urlparse(destination)
            if parsed_dest.scheme not in ("http", "https"):
                continue
            if parsed_dest.netloc.lower().removeprefix("www.") != hote_depart:
                continue
            if not parsed_dest.path.startswith(dossier_depart):
                continue
            if destination in urls_vues:
                continue
            texte_lien = " ".join(
                valeur if isinstance(valeur, str) else ""
                for valeur in (lien.get("texte"), lien.get("title"), lien.get("rel"))
            ).lower()
            texte_lien = unicodedata.normalize("NFKD", texte_lien)
            texte_lien = "".join(c for c in texte_lien if not unicodedata.combining(c))
            if "prev" in texte_lien or "precedent" in texte_lien or "back" in texte_lien:
                continue
            rel_lien = lien.get("rel") if isinstance(lien.get("rel"), str) else ""
            if "suivant" in texte_lien or "next" in texte_lien or "page suivante" in texte_lien or rel_lien.lower() == "next":
                liens_suivants.append(destination)

        # On suit le bouton Suivant jusqu'à ce qu'il n'existe plus : cela
        # évite de s'arrêter sur une simple mention du mot « conclusion ».
        if not liens_suivants:
            break
        url_courante = liens_suivants[0]

    texte_complet = nettoyer_texte_cours("\n".join(pages))
    if len(texte_complet) < 300:
        raise ValueError("Trop peu de texte a été récupéré. Vérifie que le lien DÉMARRER ouvre bien le contenu du cours.")
    return {
        "texte": texte_complet[:60000],
        "caracteres": len(texte_complet),
        "pages": len(pages),
        "url": url_depart
    }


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
    """Récupère les questions et leurs bonnes réponses pour comparer les notions."""
    resultat = (
        get_db().table("questions")
        .select("question,bonne_reponse")
        .eq("matiere", matiere)
        .limit(1000)
        .execute()
    )
    return [
        {"question": x.get("question", ""), "bonne_reponse": x.get("bonne_reponse", "")}
        for x in (resultat.data or []) if x.get("question")
    ]


def normaliser_comparaison(texte):
    """Normalise un texte pour comparer les extraits malgré la ponctuation et les espaces."""
    texte = str(texte or "").lower()
    texte = re.sub(r"[^a-z0-9àâäçéèêëìîïôöùûüÿñæœ]+", "", texte)
    return texte


MOTS_VIDES_QUESTIONS = {
    "alors", "ainsi", "au", "aucun", "aucune", "aux", "avec", "avoir",
    "ce", "ces", "cet", "cette", "comment", "dans", "de", "des", "du",
    "elle", "elles", "en", "est", "et", "eux", "il", "ils", "la", "le",
    "les", "leur", "leurs", "lors", "mais", "meme", "ne", "ni", "nos",
    "notre", "nous", "on", "ou", "par", "pas", "pour", "qu", "que", "quel",
    "quelle", "quelles", "quels", "qui", "sa", "se", "ses", "son", "sont",
    "sur", "ta", "te", "tes", "ton", "tous", "tout", "tres", "un", "une",
    "vers", "vos", "votre", "vous", "selon", "d apres", "apres", "a quelle",
    "a quoi", "quoi", "s appelait", "consistait", "permettait", "homme", "hommes",
    "premiers", "premier", "afrique", "africain", "africaine",
    # Termes de formulation qui gonflent artificiellement la ressemblance.
    "precisement", "systeme", "utilise", "utilisee", "utilises", "utilisees",
    "fabriquer", "fabrique", "fabriquee", "fabriques", "fabriquees",
    "permettre", "permet", "sert", "servait", "autre", "majeur", "majeure"
}


def mots_cles_question(texte):
    texte = unicodedata.normalize("NFKD", str(texte or "").lower())
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    mots = re.findall(r"[a-z0-9]{3,}", texte)
    return {mot for mot in mots if mot not in MOTS_VIDES_QUESTIONS}


def questions_similaires(question_a, question_b):
    """Repère les doublons probables sans confondre deux questions du même chapitre."""
    if isinstance(question_a, dict):
        texte_a = str(question_a.get("question", "") or "")
        reponse_a = str(question_a.get("bonne_reponse", "") or "")
    else:
        texte_a, reponse_a = str(question_a or ""), ""

    if isinstance(question_b, dict):
        texte_b = str(question_b.get("question", "") or "")
        reponse_b = str(question_b.get("bonne_reponse", "") or "")
    else:
        texte_b, reponse_b = str(question_b or ""), ""

    a = normaliser_comparaison(texte_a)
    b = normaliser_comparaison(texte_b)
    if not a or not b:
        return False

    # 1) Même formulation ou reformulation presque identique.
    if a == b or SequenceMatcher(None, a, b).ratio() >= 0.88:
        return True

    mots_a = mots_cles_question(texte_a)
    mots_b = mots_cles_question(texte_b)
    if not mots_a or not mots_b:
        return False

    communs = mots_a & mots_b
    jaccard = len(communs) / max(1, len(mots_a | mots_b))
    couverture = len(communs) / max(1, min(len(mots_a), len(mots_b)))

    # 2) Même notion malgré une formulation différente.
    # On exige plusieurs mots de contenu communs et une forte couverture
    # de la question la plus courte. Le seuil de Jaccard est un peu plus
    # souple pour reconnaître les reformulations qui ajoutent des précisions.
    if len(communs) >= 3 and jaccard >= 0.55 and couverture >= 0.75:
        return True

    # 3) Même réponse précise ET vocabulaire de sujet réellement partagé.
    # La réponse seule ne suffit jamais : deux questions différentes peuvent
    # légitimement avoir la même réponse.
    rep_a = normaliser_comparaison(reponse_a)
    rep_b = normaliser_comparaison(reponse_b)
    if (rep_a and rep_a == rep_b and len(rep_a) >= 6
            and len(communs) >= 2 and couverture >= 0.55):
        return True

    # 4) Une réponse complète est reprise dans l'autre question : cas fréquent
    # lorsqu'une question reformule directement le fait demandé par l'autre.
    if (rep_a and len(rep_a) >= 9 and rep_a in b and len(communs) >= 2):
        return True
    if (rep_b and len(rep_b) >= 9 and rep_b in a and len(communs) >= 2):
        return True

    return False


def filtrer_doublons_semantiques(questions, questions_deja_connues):
    """Écarte les doublons en comparant les questions ET leurs bonnes réponses."""
    references = []
    for q in questions_deja_connues:
        if isinstance(q, dict):
            if str(q.get("question", "") or "").strip():
                references.append(q)
        elif str(q or "").strip():
            references.append(str(q).strip())

    retenues = []
    doublons = 0
    for question in questions:
        if any(questions_similaires(question, ancienne) for ancienne in references):
            doublons += 1
            continue
        retenues.append(question)
        references.append(question)
    return retenues, doublons


def formater_questions_a_eviter(questions, limite=60):
    """Prépare une liste courte des questions déjà posées à transmettre à Gemini."""
    uniques = []
    vues = set()
    for question in questions:
        if isinstance(question, dict):
            texte = str(question.get("question", "") or "").strip()
        else:
            texte = str(question or "").strip()
        cle = normaliser_comparaison(texte)
        if texte and cle and cle not in vues:
            vues.add(cle)
            uniques.append(texte.replace("\n", " ")[:220])
    if not uniques:
        return "Aucune question déjà enregistrée."
    return "\n".join(f"- {q}" for q in uniques[-limite:])


def valider_questions_ia(resultat, matiere, document, type_document):
    valides = []
    rejets = {}

    def rejeter(raison):
        rejets[raison] = rejets.get(raison, 0) + 1

    texte_document = normaliser_comparaison(document.get("texte_extrait", ""))

    for q in resultat.get("questions", []):
        if not isinstance(q, dict):
            rejeter("Réponse mal structurée")
            continue

        question = str(q.get("question", "")).strip()
        options_brutes = q.get("options", [])
        bonne = str(q.get("bonne_reponse", "")).strip()
        explication = str(q.get("explication", "")).strip()
        extrait = str(q.get("source_excerpt", "")).strip()

        if not question:
            rejeter("Question vide")
            continue
        if not isinstance(options_brutes, list) or not 2 <= len(options_brutes) <= 5:
            rejeter("Nombre de choix différent de 2 à 5")
            continue

        options = [str(x).strip() for x in options_brutes]
        options_normalisees = [normaliser_texte(x) for x in options]
        if any(not x for x in options) or len(set(options_normalisees)) != len(options):
            rejeter("Choix vides ou répétés")
            continue

        # La réponse peut différer uniquement par la ponctuation ou les espaces.
        bonne_normalisee = normaliser_texte(bonne)
        correspondances = [i for i, option in enumerate(options_normalisees)
                           if option == bonne_normalisee]
        if not correspondances:
            rejeter("Bonne réponse absente des choix")
            continue
        bonne = options[correspondances[0]]

        if not explication:
            rejeter("Explication absente")
            continue
        if len(normaliser_comparaison(extrait)) < 12:
            rejeter("Extrait source trop court ou absent")
            continue
        extrait_normalise = normaliser_comparaison(extrait)
        if extrait_normalise not in texte_document:
            rejeter("Extrait source introuvable dans le texte du PDF")
            continue

        # Toutes les questions conformes sont directement utilisables en examen.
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
            "statut_reponse": "confirmee"
        })

    return valides, rejets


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

    questions_deja_connues = obtenir_questions_existantes(matiere)
    nb_doublons_semantiques = 0
    nb_enregistrees = 0
    nb_doublons = 0
    nb_confirmations_mises_a_jour = 0
    nb_valides = 0
    nb_lots = 0
    erreurs_lots = []
    rejets_totaux = {}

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
  Conserve exactement les propositions réellement présentes dans le sujet.
- Pour un COURS, crée des questions nouvelles, fidèles au cours, sans répétition.
- Ne reformule pas une question de la liste « QUESTIONS DÉJÀ PRÉSENTES » : choisis une autre notion du cours.
- Deux questions qui testent le même fait, la même date, la même technique ou la même définition sont des doublons, même si leurs mots changent.
- Répartis les questions entre différentes parties et connaissances du cours ; ne produis pas plusieurs variantes d'une seule phrase.
- Une question peut avoir de 2 à 5 propositions selon le document.
- Ne crée jamais de proposition absente du document pour compléter artificiellement.
- bonne_reponse doit correspondre à l'une des propositions.
- Propose la réponse qui te paraît correcte à partir du sujet et des documents fournis.
- Ne bloque pas une question parce qu'aucun corrigé n'est disponible.
- Si le sujet contient moins de deux propositions lisibles, ignore la question.
- source_excerpt doit être une citation fidèle et suffisamment longue du document principal.
- N'invente aucune question pour atteindre artificiellement le nombre demandé.
- Extrais aussi les questions qui existent peut-être déjà dans la banque. Les doublons seront éliminés automatiquement à l'enregistrement.

DOCUMENT PRINCIPAL ({document['titre']}) :
{document['texte_extrait']}

QUESTIONS DÉJÀ PRÉSENTES DANS LA BANQUE (à ne pas répéter pour un cours) :
{formater_questions_a_eviter(questions_deja_connues) if type_document == "cours" else "Extraction d'annale : conserver les questions du sujet."}

CORRIGÉS DISPONIBLES (à utiliser seulement pour confirmer les réponses) :
{contexte_corriges if contexte_corriges else "Aucun corrigé classé pour cette matière."}

Retourne uniquement ce JSON :
{{
  "questions": [
    {{
      "question": "texte exact ou reformulé très légèrement",
      "options": ["proposition 1", "proposition 2"],
      "bonne_reponse": "texte exact d'une proposition",
      "explication": "explication courte",
      "source_excerpt": "citation exacte du document principal",
      "statut_reponse": "confirmee"
    }}
  ]
}}
"""
        statut_ui.info(f"Traitement du lot {index}/{max_lots}…")
        try:
            resultat = appeler_gemini(prompt)
            lot, rejets_lot = valider_questions_ia(
                resultat, matiere, document, type_document
            )
            if type_document == "cours":
                lot, doublons_sem = filtrer_doublons_semantiques(lot, questions_deja_connues)
                nb_doublons_semantiques += doublons_sem
                questions_deja_connues.extend(lot)
            for raison, nombre in rejets_lot.items():
                rejets_totaux[raison] = rejets_totaux.get(raison, 0) + nombre
            nb_valides += len(lot)
            nouvelles, doublons, confirmations = enregistrer_questions(lot)
            nb_enregistrees += nouvelles
            nb_doublons += doublons
            nb_confirmations_mises_a_jour += confirmations
            nb_lots += 1
        except ErreurGeminiArret as e:
            erreurs_lots.append(f"Lot {index} : {e}")
            # Ne jamais passer au lot suivant après un quota dépassé
            # ou une indisponibilité persistante de Gemini.
            break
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
        "doublons_semantiques": nb_doublons_semantiques,
        "confirmations_mises_a_jour": nb_confirmations_mises_a_jour,
        "lots": nb_lots,
        "erreurs": erreurs_lots,
        "rejets": rejets_totaux,
        "document": document["titre"],
        "type": type_document
    }



def traiter_cours_fasoeducation(matiere, url, nombre_cible):
    """Extrait le cours complet depuis son lien DÉMARRER et génère les QCM par lots."""
    info = extraire_cours_fasoeducation(url)
    parties_url = urlparse(url).path.rstrip("/").split("/")
    nom = parties_url[-3] if len(parties_url) >= 3 else "Cours FasoEducation"
    document = {
        "titre": "Titre de la leçon",
        "storage_path": url,
        "texte_extrait": info["texte"]
    }
    questions_deja_connues = obtenir_questions_existantes(matiere)
    nb_doublons_semantiques = 0
    nb_enregistrees = 0
    nb_doublons = 0
    nb_valides = 0
    nb_lots = 0
    erreurs = []
    rejets_totaux = {}
    max_lots = (nombre_cible + TAILLE_LOT - 1) // TAILLE_LOT + 3
    barre = st.progress(0)
    statut_ui = st.empty()

    for index in range(1, max_lots + 1):
        reste = nombre_cible - nb_enregistrees
        quantite = min(TAILLE_LOT, reste)
        if quantite <= 0:
            break
        prompt = f"""
Tu es un spécialiste des concours directs du Burkina Faso.
Matière : {matiere}
Source : cours pédagogique extrait de FasoEducation.
Objectif : crée jusqu'à {quantite} QCM nouveaux, différents des précédents.

RÈGLES OBLIGATOIRES :
- Utilise exclusivement les connaissances présentes dans le cours ci-dessous.
- Le texte va de l'introduction à la conclusion.
- Ignore tout exercice, activité, quiz, évaluation et corrigé s'il en reste dans le texte.
- Crée des questions adaptées aux concours directs, précises et sans ambiguïté.
- Ne répète aucune question déjà enregistrée dans la banque ni aucune question déjà produite pendant cet import.
- Ne crée pas plusieurs formulations qui testent la même connaissance, même si les phrases sont différentes.
- Répartis les questions entre les différentes notions du cours ; privilégie une notion nouvelle plutôt qu'une reformulation.
- Une question comporte 2 à 5 propositions plausibles.
- bonne_reponse doit correspondre exactement à l'une des propositions.
- L'explication doit être fondée sur le cours.
- source_excerpt doit être une citation exacte et suffisamment longue du cours.
- N'invente aucune information et ne force pas le nombre si le cours ne le permet pas.

QUESTIONS DÉJÀ PRÉSENTES DANS LA BANQUE (ne pas les reprendre ni les reformuler) :
{formater_questions_a_eviter(questions_deja_connues)}

COURS COMPLET :
{document['texte_extrait']}

Retourne uniquement ce JSON :
{{
  "questions": [
    {{
      "question": "...",
      "options": ["...", "..."],
      "bonne_reponse": "...",
      "explication": "...",
      "source_excerpt": "...",
      "statut_reponse": "confirmee"
    }}
  ]
}}
"""
        statut_ui.info(f"Génération du lot {index}/{max_lots}…")
        try:
            resultat = appeler_gemini(prompt)
            lot, rejets_lot = valider_questions_ia(resultat, matiere, document, "cours")
            lot, doublons_sem = filtrer_doublons_semantiques(lot, questions_deja_connues)
            nb_doublons_semantiques += doublons_sem
            questions_deja_connues.extend(lot)
            for raison, nombre in rejets_lot.items():
                rejets_totaux[raison] = rejets_totaux.get(raison, 0) + nombre
            nb_valides += len(lot)
            nouvelles, doublons, _ = enregistrer_questions(lot)
            nb_enregistrees += nouvelles
            nb_doublons += doublons
            nb_lots += 1
        except ErreurGeminiArret as e:
            erreurs.append(f"Lot {index} : {e}")
            # Arrêt immédiat : aucun autre appel Gemini pour ce cours.
            break
        except Exception as e:
            erreurs.append(f"Lot {index} : {e}")
        barre.progress(min(index / max(1, max_lots), 1.0))

    statut_ui.empty()
    barre.empty()
    return {
        "document": document["titre"],
        "pages": info["pages"],
        "caracteres": info["caracteres"],
        "cible": nombre_cible,
        "valides": nb_valides,
        "enregistrees": nb_enregistrees,
        "doublons": nb_doublons,
        "doublons_semantiques": nb_doublons_semantiques,
        "lots": nb_lots,
        "erreurs": erreurs,
        "rejets": rejets_totaux
    }

def enregistrer_questions(questions):
    db = get_db()
    enregistrees = 0
    doublons = 0
    confirmations_mises_a_jour = 0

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
            "statut_reponse": "confirmee"
        }
        try:
            db.table("questions").insert(ligne).execute()
            enregistrees += 1
        except Exception as e:
            if "duplicate" in str(e).lower() or "23505" in str(e):
                doublons += 1
                # Le doublon est ignoré : la question existante est conservée.
            else:
                raise
    return enregistrees, doublons, confirmations_mises_a_jour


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

    # On mélange les questions pour varier les examens. La comparaison tient
    # compte de la formulation, des mots de contenu et de la bonne réponse.
    # Deux questions du même chapitre restent acceptées si elles évaluent
    # des connaissances distinctes.
    candidates = banque[:]
    random.shuffle(candidates)
    selection = []
    for candidate in candidates:
        if any(questions_similaires(candidate, deja) for deja in selection):
            continue
        selection.append(candidate)
        if len(selection) == nombre:
            return selection

    raise ValueError(
        f"La banque contient {len(banque)} questions pour {matiere}, mais seulement "
        f"{len(selection)} questions suffisamment différentes ont été trouvées. "
        f"Il en faut {nombre} pour cet examen. La banque contient trop de questions "
        "qui évaluent les mêmes notions. Ajoute des cours portant sur d'autres parties "
        "du programme avant de relancer l'examen."
    )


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
        st.subheader("2. Importer un cours depuis FasoEducation")
        st.caption(
            "Colle le lien du bouton DÉMARRER le cours. L'application suivra les boutons Suivant "
            "dans le même dossier et ignorera les pages d'exercices, quiz et corrigés."
        )
        url_faso = st.text_input(
            "Lien DÉMARRER le cours",
            placeholder="https://fasoeducation.bf/.../co/nom_du_cours.html",
            key="url_fasoeducation"
        )
        mat_faso = st.selectbox("Matière du cours", MATIERES, key="mat_fasoeducation")
        nombre_faso = st.number_input(
            "Nombre de QCM à générer", min_value=1, max_value=200,
            value=20, step=1, key="nombre_fasoeducation"
        )
        if st.button("Extraire le cours et générer les QCM", use_container_width=True):
            try:
                with st.spinner("Lecture des pages du cours FasoEducation…"):
                    bilan_faso = traiter_cours_fasoeducation(
                        mat_faso, url_faso, int(nombre_faso)
                    )
                st.success(
                    f"Importation terminée : {bilan_faso['enregistrees']} nouvelle(s) question(s) enregistrée(s)."
                )
                st.write(
                    f"**Pages récupérées :** {bilan_faso['pages']}  |  "
                    f"**Caractères extraits :** {bilan_faso['caracteres']}\n\n"
                    f"**Questions valides :** {bilan_faso['valides']}  |  "
                    f"**Enregistrées :** {bilan_faso['enregistrees']}  |  "
                    f"**Doublons exacts ignorés :** {bilan_faso['doublons']}  |  "
                    f"**Doublons de notion écartés :** {bilan_faso['doublons_semantiques']}  |  "
                    f"**Lots traités :** {bilan_faso['lots']}"
                )
                if bilan_faso.get("rejets"):
                    with st.expander("Détail des questions écartées"):
                        for raison, total_rejets in bilan_faso["rejets"].items():
                            st.write(f"- {raison} : **{total_rejets}**")
                for erreur in bilan_faso["erreurs"]:
                    st.error(erreur)
            except Exception as e:
                st.error(f"Importation impossible : {e}")

        st.divider()
        st.subheader("3. Vérifier les documents")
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
        st.subheader("4. Enrichir la banque de questions")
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
                        "Indique le nombre TOTAL de QCM numérotés dans le sujet "
                        "(par exemple 20 si le sujet va de la question 1 à 20). "
                        "L'application extrait ces numéros par groupes de 5. Les questions déjà "
                        "enregistrées sont automatiquement ignorées comme doublons."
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
                            f"**Enregistrées :** {bilan['enregistrees']}  |  **Doublons exacts ignorés :** {bilan['doublons']}\n"
                            f"**Doublons de notion écartés :** {bilan.get('doublons_semantiques', 0)}  |  **Lots traités :** {bilan['lots']}"
                        )
                        if (
                            (bilan["type"] == "annale" and bilan["valides"] < bilan["cible"])
                            or (bilan["type"] == "cours" and bilan["enregistrees"] < bilan["cible"])
                        ):
                            st.warning(
                                "Le nombre cible n'a pas été atteint. Certaines questions peuvent être absentes, "
                                "illisibles ou non conformes. Consulte le bilan avant de relancer le traitement."
                            )
                        if bilan.get("rejets"):
                            with st.expander("Détail des questions écartées"):
                                for raison, total_rejets in bilan["rejets"].items():
                                    st.write(f"- {raison} : **{total_rejets}**")
                        if bilan["erreurs"]:
                            for erreur in bilan["erreurs"]:
                                st.error(erreur)
                    except Exception as e:
                        st.error(str(e))
        else:
            st.info("Aucun document classé dans cette matière.")

        st.divider()
        st.subheader("5. État de la banque")
        try:
            stats = compter_questions()
            for nom_matiere, total in stats.items():
                st.write(f"{nom_matiere} : **{total}** question(s) au total")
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
                "statut_reponse": "confirmee"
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
                st.caption(f"Leçon : {erreur['source']}")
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
