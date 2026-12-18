"""Pure dialogue control tests; actual HA consumer coverage is in the E2E harness."""
import ast
from pathlib import Path
import unittest


def load_control_functions():
    # The pure helpers do not need a Home Assistant installation. Execute
    # their actual AST with the two literal command sets, not copied rules.
    source = Path(__file__).resolve().parents[1] / "nabu" / "__init__.py"
    tree = ast.parse(source.read_text())
    names = {"_DIALOGUE_START", "_DIALOGUE_STOP", "_EXPLICIT_PERCENT"}
    functions = {"dialogue_command", "dialogue_invites_reply", "_preset_refinement"}
    selected = [
        node for node in tree.body
        if (isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id in names for t in node.targets))
        or (isinstance(node, ast.FunctionDef) and node.name in functions)
    ]
    namespace = {}
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(source), "exec"), namespace)
    return namespace


class DialogueControlTests(unittest.TestCase):
    def setUp(self):
        self.rules = load_control_functions()

    def test_exact_explicit_controls(self):
        command = self.rules["dialogue_command"]
        for phrase in ("Gesprächsmodus starten.", " LASS UNS REDEN! ",
                       "Ich möchte mit dir reden"):
            self.assertEqual(command(phrase), "start")
        for phrase in ("Gespräch beenden.", "Gesprächsmodus aus"):
            self.assertEqual(command(phrase), "stop")
        for phrase in ("Ich habe nicht gesagt Gesprächsmodus starten",
                       "Wenn ich Gespräch beenden sage, was passiert?",
                       "Gesprächsmodus starten und das Licht ausschalten",
                       "Was bedeutet Gesprächsmodus starten?",
                       '"Gespräch beenden"', "Lass uns über Politik reden"):
            self.assertIsNone(command(phrase))

    def test_explicit_final_invitation_only(self):
        invite = self.rules["dialogue_invites_reply"]
        self.assertTrue(invite("Ich habe den fehlenden Teil nicht gehört.\n\n"
                               "Erzähl mir noch mal, was du sagen wolltest, dann höre ich zu."))
        self.assertTrue(invite("Sprich bitte weiter."))
        self.assertTrue(invite("Fahre fort."))
        for speech in ("Ich höre dich.", "Erzähl mir nichts davon.",
                       'Er sagte: "Erzähl mir mehr."',
                       "Erzähl mir mehr.\n\nDas war ein Zitat.",
                       "Die Aufforderung Erzähl mir mehr war unpassend."):
            self.assertFalse(invite(speech))

    def test_refined_lighting_uses_only_explicit_brightness(self):
        refine = self.rules["_preset_refinement"]
        cases = {
            "Schalte im Wohnzimmer die Beleuchtung ein, und zwar äh, das Farbwechselbad.":
                ("start_preset", None),
            "Mach die Lampen im Wohnzimmer an. Und zwar nur das Farbwechsel Bad!":
                ("start_preset", None),
            "Schalte das Licht im Wohnzimmer ein, und zwar das Farbwechselbad mit 80 Prozent.":
                ("preset", 80),
            "Mach die Lichter im Wohnzimmer an, und zwar das Farbwechselbad. Helligkeit auf 60%.":
                ("preset", 60),
            "Schalte im Wohnzimmer das Licht ein, und zwar das Farbwechselbad mit Helligkeit.":
                ("preset", None),
            "Schalte im Wohnzimmer das Licht ein, und zwar das Farbwechselbad auf 80.":
                ("preset", None),
        }
        for phrase, expected in cases.items():
            with self.subTest(phrase=phrase):
                self.assertEqual(refine(phrase), expected)

    def test_incomplete_or_conflicting_refinement_asks_for_clarification(self):
        refine = self.rules["_preset_refinement"]
        for phrase in ("Mach das Licht im Wohnzimmer an, und zwar, ähm.",
                       "Schalte das Licht im Wohnzimmer ein, und zwar das Farbwechselbad oder …",
                       "Mach die Lampen im Wohnzimmer an, und zwar das Farbwechselbad oder alle Lampen.",
                       "Mach das Licht im Wohnzimmer an, und zwar das Farbwechselbad oder lieber die Stehlampe.",
                       "Mach die Lampen im Wohnzimmer an, und zwar das Farbwechselbad, nein.",
                       "Mach im Wohnzimmer das Licht an, und zwar das Farbwechselbad aus."):
            with self.subTest(phrase=phrase):
                self.assertEqual(refine(phrase), ("clarify_preset", None))

    def test_refinement_does_not_capture_other_intents(self):
        refine = self.rules["_preset_refinement"]
        for phrase in (
            "Mach das Licht im Wohnzimmer nicht an, und zwar das Farbwechselbad.",
            "Mach das Licht im Wohnzimmer an, und zwar nicht das Farbwechselbad.",
            "Die Ansage war: Schalte im Wohnzimmer die Lampen ein, und zwar das Farbwechselbad.",
            "Schalte im Wohnzimmer die Lampen ein, und zwar ‚das Farbwechselbad‘.",
            "Schalte das Licht im Wohnzimmer ein, und zwar das Farbwechselbad?",
            "Schalte in der Küche das Licht ein, und zwar das Farbwechselbad.",
            "Schalte das Licht im Wohnzimmer ein, und zwar das Farbwechselbad in der Küche.",
            "Schalte im Wohnzimmer das Licht ein, und zwar das Farbwechselbad und den Laser.",
            "Und zwar das Farbwechselbad.",
            "Mach das Licht im Wohnzimmer an.",
            "Mach das Farbwechselbad an. Helligkeit 80%.",
        ):
            with self.subTest(phrase=phrase):
                self.assertIsNone(refine(phrase))


if __name__ == "__main__":
    unittest.main()
