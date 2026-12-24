"""Run Gigi's prop-based, collaborative storytelling activity.

The Story Quest game connects the robot framework's vision, hearing,
conversation, speech/viseme rendering, facial animation, and movement services.
A child presents a prop, confirms or names it, and alternates short story turns
with Gigi until they ask to finish.

Architecture:
    ``StoryGameActivity`` adapts the synchronous game to ``BaseActivity``.
    ``play_story_game`` accepts an existing robot instance for framework use,
    or constructs a standalone ``GigiRobot`` when called without one.

    The narrative progresses through initialization, prop discovery,
    confirmation or manual naming, alternating story turns, and farewell.
    These states are implemented sequentially rather than as separate state
    objects. Conversation history retains the system instruction and both
    participants' turns for the language model.

Dependencies and hardware:
    Uses Gigi's unified Vision-Language Model (``conversation.get_vision_response``)
    to identify any toy, prop, or object held up to the camera. Listening uses
    the robot's hearing service (Moonshine v2) when enabled; otherwise input
    is read from the terminal. Generated dialogue is passed to the robot's
    speech/viseme renderer, optionally accompanied by movement and facial
    animation. Face sequences require both the configured ``HAS_FACE``
    capability and an available face service, allowing headless operation
    (BUG-261009-04).

Lifecycle:
    Once robot initialization completes, a nested ``finally`` chain attempts
    to stop vision, stop the character, and release movement hardware, even
    when an earlier cleanup operation fails. This cleanup also applies to
    injected robots; callers should not expect their services to remain
    running after the game. Activity ``stop`` stops vision but does not itself
    interrupt the synchronous story loop.

Example:
    Run this module directly for a standalone game, or integrate an existing
    robot with ``StoryGameActivity(robot=robot).start()``.
"""

import time
import re
import random
from typing import Any

import numpy as np

from gigi.core.robot import GigiRobot as Character
from gigi.core import config as robot_config
from gigi.activities.base import BaseActivity


# --- Model and hardware configuration ---

# Older configurations may not define HAS_FACE. In that case, the presence of
# the robot's face service remains the capability check.
HAS_FACE: bool = getattr(robot_config, "HAS_FACE", True)

_VLM_TIMEOUT_FALLBACKS = (
    "that was great, thank you.",
    "thank you for sharing your thoughts.",
    "amazing discussions.",
)


# --- VLM prop identification ---

def capture_prop_frame(
    vision: Any,
    timeout: float = 12.0,
    settle_delay: float = 2.0,
) -> np.ndarray | None:
    """Wait briefly for a child to hold up a prop and return a camera frame.

    Monitors ``vision.motion_score`` when available so capture happens once
    the object stops moving, falling back to the latest frame after
    ``settle_delay`` seconds.
    """
    if vision is None:
        return None

    start = time.time()
    seen_motion = False
    stable_since: float | None = None
    latest_frame: np.ndarray | None = None

    while (time.time() - start) < max(0.1, float(timeout)):
        elapsed = time.time() - start
        frame = vision.get_latest_frame()
        if frame is not None:
            latest_frame = frame

        motion_score = getattr(vision, "motion_score", None)
        motion_thr = float(getattr(vision, "motion_threshold", 6.0) or 6.0)
        if motion_score is not None:
            try:
                score = float(motion_score)
            except (TypeError, ValueError):
                score = 0.0
            if score >= motion_thr:
                seen_motion = True
                stable_since = None
            elif seen_motion:
                if stable_since is None:
                    stable_since = time.time()
                elif (time.time() - stable_since) >= 0.5 and latest_frame is not None:
                    return latest_frame

        if elapsed >= settle_delay and latest_frame is not None and not seen_motion:
            return latest_frame

        time.sleep(0.15)

    return latest_frame


def identify_prop_with_vlm(
    conversation: Any,
    frame: np.ndarray | None,
) -> str | None:
    """Identify the object held in front of the camera using the unified VLM.

    Returns a short cleaned object name (1-3 words), or ``None`` if no frame
    was supplied, no object was detected, or the VLM returned a fallback phrase.
    """
    if conversation is None or frame is None:
        return None

    get_vision = getattr(conversation, "get_vision_response", None)
    if not callable(get_vision):
        return None

    system_prompt = (
        "You are Gigi's eyes. Identify the single main object held in front "
        "of the camera in 1 to 3 simple words for a child."
    )
    user_prompt = (
        "What toy, prop, or object is the person holding up to the camera? "
        "Reply with ONLY the short 1-3 word object name (for example: teddy bear, "
        "dinosaur, red car, storybook). If no object is being held up, reply ONLY with NONE."
    )

    try:
        raw = get_vision(frame, user_prompt=user_prompt, system_prompt=system_prompt)
    except Exception as exc:
        print(f"[Story Game] VLM prop identification error: {exc}")
        return None

    cleaned = clean_response(raw)
    if not cleaned:
        return None

    lower_check = cleaned.strip().lower()
    if lower_check in _VLM_TIMEOUT_FALLBACKS:
        return None

    # Strip surrounding quotes/punctuation and leading English articles.
    normalized = cleaned.strip(" \t\r\n.,!?;:\"'`()[]{}")
    normalized = re.sub(r"^(?:a|an|the)\s+", "", normalized, flags=re.IGNORECASE).strip()
    if not normalized:
        return None

    no_obj_tokens = ("none", "nothing", "no object", "no toy", "no prop", "n/a", "unknown")
    low_norm = normalized.lower()
    if low_norm in no_obj_tokens or low_norm.startswith("no object") or low_norm.startswith("nothing"):
        return None

    # Cap at 4 words in case the small VLM adds brief extra trailing text.
    words = normalized.split()
    if len(words) > 4:
        normalized = " ".join(words[:4])

    return normalized


# --- Dialogue input and response normalization ---

def clean_response(text: str | None) -> str:
    """Remove common speaker labels and appended dialogue from model text.

    Args:
        text: Model response to clean. ``None`` or an empty string is accepted.

    Returns:
        str: Stripped response with an initial recognized speaker label removed
        and any subsequent labeled dialogue discarded.

    Raises:
        TypeError: If a truthy non-string value is supplied.

    Example:
        >>> clean_response("Gigi: The dragon smiled.\\nStudent: Then what?")
        'The dragon smiled.'
    """
    if not text:
        return ""
    # Strip the first speaker label, then stop at a new labeled dialogue turn.
    text = re.sub(r"^(robot:|assistant:|student:|gigi:)\s*", "", text.strip(), flags=re.IGNORECASE)
    text = re.split(r"\n\s*(student:|robot:|user:|assistant:|gigi:)", text, flags=re.IGNORECASE)[0]
    return text.strip()


def get_user_input(gigi: Character, timeout: float = 12) -> str:
    """Collect one spoken or typed contribution.

    Args:
        gigi: Robot providing hearing and ``listen_backchannel`` services.
        timeout: Listening duration in seconds, forwarded to the robot.
            Terminal input is blocking and does not use this timeout.

    Returns:
        str: Joined recognized speech or stripped terminal input. Terminal EOF
        or keyboard interruption returns ``"the end"`` for graceful termination.

    Raises:
        Exception: Hearing or listening service errors propagate to the caller.
        TypeError: If recognized text entries are not strings.
    """
    if gigi.hearing:
        # Discard earlier recognition results so only this turn is collected.
        gigi.hearing.texts = []
        print(f"[Story Game] Listening for {timeout} seconds...")
        gigi.listen_backchannel(timeout=timeout)
        heard = " ".join(gigi.hearing.texts).strip()
        print(f"[Story Game] Heard: '{heard}'")
        return heard
    else:
        print("\n[Story Game] (Hearing disabled) Please type your story continuation in the terminal:")
        try:
            res = input("> ").strip()
            return res
        except (KeyboardInterrupt, EOFError):
            return "the end"


def parse_confirmation(text: str | None) -> bool:
    """Check for a recognized affirmative token in a response.

    This is a lightweight token test, not semantic interpretation: a response
    containing an affirmative word is accepted even if it also contains a
    negation.

    Args:
        text: Spoken or typed confirmation. Empty input is not affirmative.

    Returns:
        bool: Whether at least one recognized affirmative token occurs.

    Raises:
        AttributeError: If a truthy non-string value is supplied.

    Example:
        >>> parse_confirmation("Yes, that is my bear!")
        True
    """
    if not text:
        return False
    text_lower = text.lower().strip()
    yes_words = ["yes", "yeah", "yep", "sure", "correct", "right", "uh-huh", "y"]
    words = re.findall(r'\b[\w-]+\b', text_lower)
    return any(word in yes_words for word in words)


# --- Synchronous narrative and robot lifecycle ---

def play_story_game(gigi_instance: Character | None = None) -> None:
    """Run prop discovery and alternating child/robot story turns.

    Model setup precedes robot construction. Prop discovery lasts up to 30
    seconds; missing or rejected detections fall back to asking the child.
    Each nonempty child story turn is added to conversation history, followed
    by one model-generated sentence or a fallback sentence on failure.

    Args:
        gigi_instance: Existing robot to use, or ``None`` to construct a
            standalone character. Injected robots undergo the same shutdown
            and movement-release sequence as locally constructed robots.

    Returns:
        None.

    Raises:
        Exception: Robot construction errors or cleanup failures may propagate.
            Model setup and ordinary gameplay exceptions are printed and
            handled locally.
        KeyboardInterrupt: Interruptions outside terminal input propagate
            after cleanup when the gameplay cleanup scope has been entered.

    Example:
        >>> play_story_game(gigi_instance=robot)  # doctest: +SKIP
    """
    print("====================================================")
    print("             GIGI Story Quest Game Demo             ")
    print("====================================================")

    # Instance injection avoids creating a second robot in framework use.
    if gigi_instance is not None:
        gigi = gigi_instance
    else:
        gigi = Character(character_name="fuzzy", wakeup=True, activity="StoryGame")
    time.sleep(2)

    try:
        # Vision runs in the background; inference polls its latest frame.
        if gigi.vision:
            print("[Story Game] Starting background vision system...")
            gigi.vision.run_vision()
            time.sleep(1.0)

        # run_character delegates speech/viseme rendering and optional movement
        # to the robot framework rather than driving hardware directly here.
        gigi.run_character(
            viseme_data={'text': "Hi there! Let's tell a magical make-belief story together!", 'file': None},
            movement_data='wave_hello'
        )

        gigi.run_character(
            viseme_data={'text': "Can you bring a toy, a doll, or any cool prop to play with? Hold it up in front of my camera so I can see what you brought!", 'file': None},
            movement_data='open_arms'
        )

        # State: discover a prop using Gigi's unified VLM.
        detected_prop: str | None = None
        if gigi.vision and gigi.conversation:
            start_time = time.time()
            print("[Story Game] Looking for prop with VLM (up to 3 snapshots within 20s)...")
            for attempt in range(1, 4):
                remaining = 20.0 - (time.time() - start_time)
                if remaining <= 0.5:
                    break
                frame = capture_prop_frame(
                    gigi.vision,
                    timeout=min(remaining, 7.0),
                    settle_delay=2.0 if attempt == 1 else 1.5,
                )
                if frame is None:
                    continue
                detected_prop = identify_prop_with_vlm(gigi.conversation, frame)
                if detected_prop:
                    print(f"[Story Game] VLM detected prop on attempt {attempt}: '{detected_prop}'")
                    break
                time.sleep(0.5)

        # State: confirm the visual guess or ask for a manually named prop.
        if detected_prop:
            gigi.run_character(
                viseme_data={'text': f"Oh! I see you brought a {detected_prop}! Is that what we are playing with?", 'file': None}
            )
            confirm_resp = get_user_input(gigi, timeout=8)
            if not parse_confirmation(confirm_resp):
                gigi.run_character(
                    viseme_data={'text': "Oh, my silly robot eyes! What is the name of the toy you brought?", 'file': None}
                )
                prop_resp = get_user_input(gigi, timeout=8)
                if prop_resp:
                    # Reduce a natural-language answer to a prop name using
                    # the robot's configured conversation backend.
                    system_extract = "Extract exactly the name of the toy or object the user mentions they brought. Reply with ONLY the noun (e.g. 'car', 'dinosaur', 'doll')."
                    raw_extract = gigi.conversation.get_response(system_extract, prop_resp)
                    detected_prop = clean_response(raw_extract)
                else:
                    detected_prop = "toy"
        else:
            gigi.run_character(
                viseme_data={'text': "I couldn't quite see what you have. What is the name of the toy you brought to play with?", 'file': None}
            )
            prop_resp = get_user_input(gigi, timeout=8)
            if prop_resp:
                system_extract = "Extract exactly the name of the toy or object the user mentions they brought. Reply with ONLY the noun (e.g. 'car', 'dinosaur', 'doll')."
                raw_extract = gigi.conversation.get_response(system_extract, prop_resp)
                detected_prop = clean_response(raw_extract)
            else:
                detected_prop = "magic toy"

        print(f"[Story Game] Confirmed prop: {detected_prop}")
        gigi.log_variable("prop", detected_prop)

        # State: establish the story and invite the child's opening turn.
        gigi.run_character(
            viseme_data={'text': f"Excellent! A {detected_prop}! That is a perfect prop for our make-belief adventure.", 'file': None},
            movement_data='clap'
        )
        # BUG-261009-04: headless robots may omit the face attribute entirely.
        if HAS_FACE and getattr(gigi, "face", None):
            gigi.face.run_sequence('smile')

        gigi.run_character(
            viseme_data={'text': f"You start first! Tell me the first line of the story with your {detected_prop}.", 'file': None}
        )

        story_history: list[dict[str, str]] = []
        system_prompt = (
            f"You are Gigi, a friendly and perky social robot. You are playing a make-belief story game with a child "
            f"who brought a {detected_prop}. You are taking turns telling the story. Continue the story with exactly "
            f"ONE short, highly imaginative, child-friendly sentence. Do not repeat speaker names or write list points."
        )
        story_history.append({"role": "system", "content": system_prompt})

        # State: alternate turns until a child utterance requests termination.
        game_active = True
        while game_active:
            if gigi.vision:
                gigi.lookat_something(what="face", timeout=1.5)

            child_turn = get_user_input(gigi, timeout=20)

            if not child_turn:
                # Silence prompts another child turn without changing history.
                gigi.run_character(
                    viseme_data={'text': "I'm listening! What happens next in our story?", 'file': None}
                )
                continue

            # Termination uses substring matching to recognize common phrases
            # embedded in longer utterances.
            lower_turn = child_turn.lower()
            finish_phrases = ["the end", "i am done", "finished", "stop the story", "bye bye", "that's it", "quit"]
            if any(phrase in lower_turn for phrase in finish_phrases):
                gigi.run_character(
                    viseme_data={'text': "Oh, what a wonderful adventure we had! The end! You are a great storyteller!", 'file': None},
                    movement_data='clap'
                )
                if HAS_FACE and getattr(gigi, "face", None):
                    gigi.face.run_sequence('smile')
                game_active = False
                break

            story_history.append({"role": "user", "content": f"Child: {child_turn}"})

            # A short acknowledgement keeps the exchange responsive before
            # the synchronous language-model request.
            fillers = [
                "Oh! And then?",
                "That is so exciting!",
                "Wow! Let's see what happens next...",
                "Ooh! That is a fun twist!"
            ]
            gigi.run_character(viseme_data={'text': random.choice(fillers), 'file': None})

            try:
                raw_resp = gigi.conversation.chat(story_history)
                gigi_continuation = clean_response(raw_resp)

                # Enforce a short turn with a punctuation-based sentence split;
                # this is intentionally not a full linguistic sentence parser.
                sentences = re.split(r'(?<=[.!?])\s+', gigi_continuation)
                if sentences:
                    gigi_continuation = sentences[0].strip()

                print(f"[Story Game] Gigi story turn: {gigi_continuation}")
                story_history.append({"role": "assistant", "content": f"Gigi: {gigi_continuation}"})

                movement = random.choice(['open_arms', 'look_from_side_to_side', 'clap', 'home'])

                gigi.run_character(
                    viseme_data={'text': gigi_continuation, 'file': None},
                    movement_data=movement
                )
            except Exception as e:
                # Keep storytelling available when generation or rendering
                # fails, and retain the fallback in subsequent model context.
                print(f"[Story Game] LLM continuation error: {e}")
                fallback_continuation = f"Then, all of a sudden, the {detected_prop} started to float in the air!"
                gigi.run_character(
                    viseme_data={'text': fallback_continuation, 'file': None},
                    movement_data='open_arms'
                )
                story_history.append({"role": "assistant", "content": f"Gigi: {fallback_continuation}"})

            # Log narrative turns without including the model instruction.
            gigi.log_variable("story_turns", [item for item in story_history if item["role"] != "system"])

        # State: farewell and return movement to its home position.
        gigi.run_character(
            viseme_data={'text': "Thanks for playing make-belief stories with me today. Goodbye!", 'file': None},
            movement_data='wave_hello'
        )
        if gigi.movement:
            gigi.movement.home_position()

    except Exception as e:
        print(f"[Story Game] Error: {e}")
    finally:
        # Nested finally blocks ensure later cleanup is attempted even if
        # stopping vision or the character raises. Cleanup failures propagate.
        try:
            if gigi.vision:
                gigi.vision.stop_vision()
        finally:
            try:
                gigi.stop_character()
            finally:
                if hasattr(gigi, "movement") and gigi.movement:
                    gigi.movement.release()
        print("[Story Game] Gigi Story Quest finished cleanly.")


# --- Framework activity adapter ---

class StoryGameActivity(BaseActivity):
    """Expose Story Quest through the framework's activity lifecycle.

    ``start`` runs the game synchronously using the inherited robot reference.
    ``stop`` updates the base activity state and stops vision; it does not
    independently cancel the running dialogue loop.

    Args:
        robot: Robot instance to inject into the game. If ``None``, standalone
            robot construction is delegated to ``play_story_game``.

    Example:
        >>> activity = StoryGameActivity(robot=robot)  # doctest: +SKIP
        >>> activity.start()  # doctest: +SKIP
    """

    def __init__(self, robot: Character | None = None) -> None:
        """Initialize the adapter with its registered activity name.

        Args:
            robot: Existing robot, or ``None`` for standalone game creation.

        Returns:
            None.

        Raises:
            Exception: Errors from the base activity initializer propagate.
        """
        super().__init__(name="story_game", robot=robot)

    def start(self) -> None:
        """Mark the activity started and run the game synchronously.

        Args:
            None.

        Returns:
            None: Returns when gameplay and cleanup have completed.

        Raises:
            Exception: Base lifecycle, robot construction, or game cleanup
                errors may propagate.
        """
        super().start()
        play_story_game(self.robot)

    def stop(self) -> None:
        """Mark the activity stopped and stop the injected robot's vision.

        This method does not set a cancellation flag for ``play_story_game``;
        normal dialogue termination remains driven by the child's input.

        Args:
            None.

        Returns:
            None.

        Raises:
            Exception: Base lifecycle or vision shutdown errors propagate.
        """
        super().stop()
        if self.robot and getattr(self.robot, "vision", None):
            self.robot.vision.stop_vision()


# --- Standalone entry point ---

if __name__ == "__main__":
    play_story_game()
