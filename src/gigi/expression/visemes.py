"""
Coordinate speech playback, mouth animation, and speech-related robot behavior.

This module provides the ``Viseme`` bridge between the robot's ``Speech`` audio
component and its ``Face`` sprite renderer. ``Speech.update_audio_objects``
loads or synthesizes audio and caches its amplitude envelope; this module does
not extract the envelope itself. Each envelope sample is mapped to a discrete
mouth sprite frame, producing amplitude-driven lip synchronization rather than
phoneme recognition.

Playback runs in a daemon thread while face rendering runs in the calling
thread. A shared, single-element ``start_time_container`` communicates the
actual audio start time from ``Speech.play_audio`` to the renderer. A shared
``threading.Event`` coordinates stopping according to the playback and rendering
components' contracts. ``sync_offset`` adjusts the renderer's time reference.

When attached to a robot character, the engine also records spoken text or
audio-file playback in ``activity_log``. Spoken text is checked against names
in ``egocentric_db`` so the robot can redirect its gaze toward a recognized
person through ``lookat_person``.

Dependencies and integration:
    Requires Python 3.10+, ``gigi.expression.face_display.Face``, and
    ``gigi.expression.speech.Speech``. Display initialization, character assets,
    audio loading/synthesis, envelope extraction, and audio output are owned by
    those components. Their configured display and audio backends must be
    available when constructing default dependencies or playing speech.
    Injecting existing ``Face`` and ``Speech`` instances allows the robot
    framework to reuse its configured resources.

Design notes:
    Mouth frames use the renderer's one-based string indices. The engine uses
    the configured ``talk`` sequence length, falling back to four frames if no
    such sequence is found. The existing ``Speech.sample_rate`` value is passed
    unchanged as the renderer's ``delay``; its interpretation belongs to the
    cooperating components.

    ``run_viseme`` is synchronous from the caller's perspective and is not
    designed for concurrent calls sharing the same face, speech, or character.
    Playback must publish a start time: the startup wait has no timeout, so a
    playback worker that exits without publishing one leaves the caller waiting.
"""

import time
import threading
import re
from typing import Optional, Dict, Any, List, Sequence

from gigi.expression.face_display import Face
from gigi.expression.speech import Speech


# --- Lightweight Text-to-Viseme Engine (English + Spanish, zero deps) ---

_DIGRAPH_VISEMES: Dict[str, str] = {
    "th": "TH",
    "sh": "SZ",
    "ch": "SZ",
    "ph": "FV",
    "wh": "OO",
    "qu": "OO",
    "oo": "OO",
    "ee": "EE",
    "ea": "EE",
    "ie": "EE",
    "ou": "OH",
    "ow": "OH",
    "oa": "OH",
    "ai": "EE",
    "ay": "EE",
    "oi": "OH",
    "oy": "OH",
    "au": "AA",
    "aw": "AA",
    "ue": "OO",
}

_CHAR_VISEMES: Dict[str, str] = {
    "p": "MBP",
    "b": "MBP",
    "m": "MBP",
    "f": "FV",
    "v": "FV",
    "s": "SZ",
    "z": "SZ",
    "c": "SZ",
    "x": "SZ",
    "j": "SZ",
    "g": "IH",
    "k": "IH",
    "q": "OO",
    "t": "TH",
    "d": "TH",
    "n": "IH",
    "l": "TH",
    "r": "IH",
    "h": "AA",
    "y": "EE",
    "w": "OO",
    "a": "AA",
    "e": "EE",
    "i": "IH",
    "o": "OH",
    "u": "OO",
}


def text_to_visemes(text: str) -> List[str]:
    """Convert plain English or Spanish text into a phonetic viseme sequence.

    Uses fast zero-dependency rule-based grapheme mapping with common digraphs
    (``th``, ``sh``, ``ch``, ``ph``, ``oo``, ``ee``, ``ou``...), silent-prefix
    and silent-trailing-``e`` handling, and punctuation pause markers (``SIL``).
    """
    if not text:
        return []

    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+|[.,!?;:]", text)
    out: List[str] = []

    for tok in tokens:
        if tok in ".,!?;:":
            if out and out[-1] != "SIL":
                out.append("SIL")
            continue

        word = tok.lower().replace("'", "")
        # Normalize common accented vowels for Spanish bilingual activities.
        for src, dst in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ñ", "n")):
            word = word.replace(src, dst)

        if not word:
            continue

        # Handle silent leading digraphs (knight -> nite, write -> rite)
        i = 0
        if len(word) >= 3 and word[:2] in ("kn", "wr", "gn"):
            i = 1

        # Drop silent trailing 'e' on longer words (e.g., "smile" -> "smil")
        end = len(word)
        if end >= 4 and word.endswith("e") and word[-2] not in "aeiouy":
            end -= 1

        while i < end:
            pair = word[i : i + 2]
            if len(pair) == 2 and pair in _DIGRAPH_VISEMES:
                vis = _DIGRAPH_VISEMES[pair]
                i += 2
            else:
                ch = word[i]
                vis = _CHAR_VISEMES.get(ch, "IH")
                i += 1
            if not out or out[-1] != vis:
                out.append(vis)

    return out


def align_visemes_to_envelope(
    visemes: Sequence[str],
    envelope: Sequence[float],
    silence_threshold: float = 0.06,
) -> List[str]:
    """Align a sequence of viseme labels onto an acoustic amplitude envelope.

    Silent frames (``env < silence_threshold``) emit ``"SIL:0.00"``. Voiced
    regions step proportionally across ``visemes`` and emit
    ``"<VISEME>:<openness:.2f>"`` tokens suitable for ``ProceduralFaceRenderer``.
    """
    n_env = len(envelope)
    if n_env == 0:
        return []
    if not visemes:
        result = []
        for env in envelope:
            v = min(1.0, max(0.0, float(env)))
            if v < silence_threshold:
                result.append("SIL:0.00")
            elif v < 0.35:
                result.append(f"IH:{v:.2f}")
            elif v < 0.68:
                result.append(f"OH:{v:.2f}")
            else:
                result.append(f"AA:{v:.2f}")
        return result

    active_indices = [
        idx for idx, env in enumerate(envelope)
        if float(env) >= silence_threshold
    ]
    if not active_indices:
        return ["SIL:0.00"] * n_env

    # Strip SIL markers for voiced slot mapping; envelope silences carry pauses.
    voiced_visemes = [v for v in visemes if v != "SIL"]
    if not voiced_visemes:
        return ["SIL:0.00"] * n_env
    n_vis = len(voiced_visemes)
    n_active = len(active_indices)

    out = ["SIL:0.00"] * n_env
    for rank, env_idx in enumerate(active_indices):
        env_val = min(1.0, max(0.0, float(envelope[env_idx])))
        v_idx = min(n_vis - 1, int((rank * n_vis) / max(1, n_active)))
        vis_name = voiced_visemes[v_idx]
        # Scale openness organically with amplitude while keeping shape readable.
        openness = min(1.0, max(0.28, 0.32 + 0.68 * env_val))
        if vis_name == "MBP":
            openness = min(1.0, max(0.55, env_val))
        out[env_idx] = f"{vis_name}:{openness:.2f}"
    return out


class Viseme:
    """Coordinate amplitude-driven mouth sprites with speech audio playback.

    The engine can generate a mouth sequence without playback or synchronously
    render it while a worker thread plays the corresponding audio.

    Attributes:
        face (Face): Renderer and source of character mouth sprite sequences.
        speech (Speech): Audio loader/synthesizer, envelope cache, and player.
        sync_offset (float): Time offset subtracted from the audio start time
            before passing it to the renderer. Defaults to zero.
        character (Optional[Any]): Optional robot character attached by the
            surrounding framework. Used for activity logging and gaze control.

    Example:
        Reuse a robot's existing display and speech components::

            viseme = Viseme(face=robot.face, speech=robot.speech)
            viseme.character = robot
            viseme.run_viseme(text="Hello!")

    Notes:
        Dependencies are created only when the corresponding argument is
        ``None``. This preserves explicitly supplied component instances.
    """

    # --- Initialization ---

    def __init__(self, face: Optional[Face] = None, speech: Optional[Speech] = None, character_name: str = "fuzzy"):
        """Initialize the engine with injected or default components.

        Args:
            face: Existing face renderer. If ``None``, create a full-screen
                ``Face`` using ``character_name``.
            speech: Existing speech component. If ``None``, create ``Speech``.
            character_name: Character asset name for the default face renderer.
                Ignored when ``face`` is supplied.

        Returns:
            None.

        Raises:
            Exception: Initialization errors from ``Face`` or ``Speech``
                propagate unchanged, including backend or asset failures.
        """
        self.face: Face = face if face is not None else Face(character=character_name, full_screen=True)
        self.speech: Speech = speech if speech is not None else Speech()
        self.sync_offset: float = 0.0
        self.character: Optional[Any] = None

    # --- Envelope-to-Sprite Mapping ---

    def set_viseme(self, envelope_: List[float], text: Optional[str] = None) -> Dict[str, Any]:
        """Map audio amplitude samples to mouth frames or phonetic viseme tokens.

        When ``text`` is omitted (legacy mode), emits one-based sprite indices
        ``"1".."N"`` for 100% backward compatibility. When ``text`` is supplied
        and the attached face uses ``render_mode == "procedural"``, aligns
        phonetic visemes from ``text_to_visemes(text)`` onto ``envelope_`` and
        emits ``"<VISEME>:<openness>"`` tokens.
        """
        if (
            text
            and getattr(self.face, "render_mode", "sprite") == "procedural"
        ):
            viseme_seq = text_to_visemes(text)
            tokens = align_visemes_to_envelope(viseme_seq, envelope_)
            return {"Mouth": ("talk", tokens)}

        mouth_sequences = self.face.character["part_sequence"]["Mouth"]
        talk_length = 4
        for seq in mouth_sequences:
            if seq[0] == "talk":
                talk_length = len(seq[1])
                break

        # Sprite indices are one-based strings. Cap the upper endpoint so an
        # amplitude of 1.0 selects N rather than the nonexistent frame N + 1.
        frames = []
        for env in envelope_:
            clamped_env = min(1.0, max(0.0, env))
            frames.append(str(min(talk_length, max(1, int(clamped_env * talk_length) + 1))))
        talk_sequence = {
            "Mouth": ("talk", frames)
        }
        return talk_sequence

    # --- Sequence Generation Without Playback ---

    def generate_viseme_sequence(self, text: Optional[str] = None, file: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Load or synthesize audio and return its mouth animation sequence."""
        actual_file = self.speech.update_audio_objects(file=file, text=text)
        if actual_file and actual_file in self.speech.audio_objects:
            envelope = self.speech.audio_objects[actual_file]["envelope"]
            return self.set_viseme(envelope, text=text)
        return None

    # --- Coordinated Playback and Character Behavior ---

    def run_viseme(self, text: Optional[str] = None, file: Optional[str] = None) -> None:
        """Play speech and synchronously render its amplitude-driven mouth frames.

        Before preparing audio, record the requested activity on an attached
        character. Text is logged unless the last entry already contains the
        same text; file-only requests are logged on every call. For text
        requests, the first recognized name matching a case-insensitive regex
        word boundary triggers ``lookat_person`` when that method is available.

        Audio playback runs in a daemon thread. The caller polls the shared
        start-time slot at one-millisecond intervals, then renders using the
        published time minus ``sync_offset``. After rendering returns, it joins
        the playback thread.

        Args:
            text: Text to synthesize and optionally log or inspect for names.
            file: Audio file to load and play. When text is truthy, text takes
                precedence for logging and gaze checks; audio source selection
                remains the speech component's responsibility.

        Returns:
            None. If audio preparation does not yield a cached file, prints an
            error message and returns without starting playback or rendering.

        Raises:
            Exception: Errors from character behavior, audio preparation, or
                face rendering in the calling thread propagate unchanged.
            KeyError: Required cached envelope or face configuration is missing.
            IndexError: Mouth sequence configuration is malformed.
            TypeError: Character state, recognized names, or envelope values
                have incompatible types.
            ValueError: An envelope sample cannot be converted to an integer.
            OverflowError: An envelope sample is infinite.

        Notes:
            Character logging and gaze changes occur before audio preparation,
            even if preparation subsequently fails. Playback-thread exceptions
            are not propagated to the caller. The playback implementation must
            populate ``start_time_container[0]`` to complete the startup wait.
            The shared stop event is passed to both cooperating components;
            this method does not set it itself.
        """
        # Character integration is optional: standalone playback requires only
        # the face and speech components.
        if hasattr(self, "character") and self.character:
            if text:
                if not hasattr(self.character, "activity_log"):
                    self.character.activity_log = []
                # Suppress only consecutive duplicate text entries, not all
                # repetitions of a phrase across the character's history.
                if not self.character.activity_log or self.character.activity_log[-1].get("text") != text:
                    self.character.activity_log.append({
                        "speaker": "Gigi",
                        "text": text,
                        "timestamp": time.time(),
                    })
            elif file:
                if not hasattr(self.character, "activity_log"):
                    self.character.activity_log = []
                self.character.activity_log.append({
                    "speaker": "Gigi",
                    "text": f"[Plays audio file: {file}]",
                    "timestamp": time.time(),
                })

            # Escape names so regex metacharacters are treated literally.
            # Database iteration order determines which name wins if several
            # people are mentioned; boundaries avoid matching within words.
            if text and hasattr(self.character, "egocentric_db"):
                matched_name = None
                for name in self.character.egocentric_db.keys():
                    if re.search(r"\b" + re.escape(name) + r"\b", text, re.IGNORECASE):
                        matched_name = name
                        break
                if matched_name and hasattr(self.character, "lookat_person"):
                    print(f"[Viseme Gaze] Matched '{matched_name}' in viseme text: redirecting gaze.")
                    self.character.lookat_person(matched_name)

        # Resolve audio through Speech so synthesis, loading, caching, and
        # amplitude envelope extraction remain centralized in that component.
        actual_file = self.speech.update_audio_objects(file=file, text=text)
        if not actual_file or actual_file not in self.speech.audio_objects:
            print("ERROR: Could not load or generate speech audio.")
            return

        envelope = self.speech.audio_objects[actual_file]["envelope"]
        talk_sequence = self.set_viseme(envelope, text=text)

        # A mutable single-element list lets the worker publish its actual
        # playback start time using Speech.play_audio's existing interface.
        # Thread creation time is not a reliable substitute because the audio
        # backend may need time to prepare output before playback begins.
        start_time_container: List[Optional[float]] = [None]
        stop_event = threading.Event()

        speech_thread = threading.Thread(
            target=self.speech.play_audio,
            args=(actual_file, stop_event, start_time_container, "audio"),
            daemon=True,
        )
        speech_thread.start()

        # Wait for the playback component to publish its synchronization anchor.
        wait_start = time.time()
        while (
            start_time_container[0] is None
            and speech_thread.is_alive()
            and time.time() - wait_start < 3.0
        ):
            time.sleep(0.001)

        start_time = start_time_container[0]
        if start_time is None:
            start_time = time.time()
        self.face.generate_face(
            parts_selected=talk_sequence,
            stop_event=stop_event,
            stop_condition=None,
            delay=self.speech.sample_rate,
            start_time=start_time - self.sync_offset,
        )

        # Keep this API synchronous even if face rendering finishes first.
        speech_thread.join()
