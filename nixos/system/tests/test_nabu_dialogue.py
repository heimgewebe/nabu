"""Pure dialogue control tests; actual HA consumer coverage is in the E2E harness."""
import ast
from pathlib import Path
import unittest


def load_control_functions():
    # The pure helpers do not need a Home Assistant installation. Execute
    # their actual AST with the two literal command sets, not copied rules.
    source = Path(__file__).resolve().parents[1] / "nabu" / "__init__.py"
    tree = ast.parse(source.read_text())
    names = {"_DIALOGUE_START", "_DIALOGUE_STOP"}
    functions = {"dialogue_command", "dialogue_invites_reply"}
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


if __name__ == "__main__":
    unittest.main()
