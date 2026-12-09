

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

