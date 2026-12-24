"""Load transcripts, split documents, and create embedding models."""

from youtube_transcript_api import YouTubeTranscriptApi
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_huggingface import HuggingFaceEmbeddings


def load_transcript(video_id):
    transcript_list = YouTubeTranscriptApi().fetch(video_id)
    return " ".join(chunk.text for chunk in transcript_list)


def create_embeddings():
    return HuggingFaceEmbeddings(
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        model_kwargs={"device": "cpu"},
        show_progress=False,
        encode_kwargs={"normalize_embeddings": True},
    )


def chunk_documents(documents, chunk_size=1000, chunk_overlap=200):
    """Split loaded documents while retaining source and image metadata."""
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size, chunk_overlap=chunk_overlap, length_function=len,
    )
    return splitter.split_documents(documents)
