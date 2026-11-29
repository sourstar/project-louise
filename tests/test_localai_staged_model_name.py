"""Staged server patch 0043: every backend is given its model's NAME, the key of
the load in force (docs/notes/vega.md §14; docs/09 §9.12, the loads).

Held here: the server adds LOCALAI_MODEL_NAME after the model's own env, so no
model's file names it otherwise; it is the variable VeGa's wrapper reads; the
patch is a mail under LocalAI's policy with its spec."""
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "deploy" / "localai" / "patches" / "staged" / "0043-model-name-for-the-backends.patch"
TEXT = PATCH.read_text(encoding="utf-8")


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


FILES = _sections(TEXT)


def test_it_is_a_mail_under_localai_s_policy_with_its_spec():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.M)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.M | re.I)
    assert sorted(FILES) == ["pkg/model/model_name_env.go", "pkg/model/model_name_env_test.go",
                             "pkg/model/process.go"]


def test_the_name_is_added_after_the_model_s_own_env():
    hunk = FILES["pkg/model/process.go"]
    # right after the loop over the model's own variables closes, before the platform's hooks
    assert re.search(r" \t\t}\n \t}\n \n\+\t// The model's name.*\n.*\n\+\tenv = append\(env, modelNameEnv\(id\)\)\n\+\n"
                     r" \tenv = vulkanICDEnv\(workDir, env\)", hunk)
    assert 'const ModelNameEnv = "LOCALAI_MODEL_NAME"' in FILES["pkg/model/model_name_env.go"]
    # and the spec proves it: a model file's own value loses to the server's
    spec = FILES["pkg/model/model_name_env_test.go"]
    assert 'ModelNameEnv: "a-model-s-file-says-otherwise"' in spec
    assert 'Expect(names).To(Equal([]string{"louise-describe-qwen3.6-35b-a3b"}))' in spec


def test_it_is_the_variable_the_wrapper_reads():
    name = "vega_wrapper_for_model_name_test"
    spec = importlib.util.spec_from_file_location(name, ROOT / "deploy" / "vega" / "vega_wrapper.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    assert module.MODEL_NAME_ENV == "LOCALAI_MODEL_NAME"
