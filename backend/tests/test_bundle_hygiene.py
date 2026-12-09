"""守护测试：校验 Rust `include_str!` 路径完整性与拼接全局命名空间零符号冲突。"""

import ast
import re
import unittest
from collections import defaultdict
from pathlib import Path

from backend.tests import BACKEND_ROOT

RUST_SRC_DIR = BACKEND_ROOT.parent / "src-tauri" / "src"
INCLUDE_RE = re.compile(r'include_str!\("\.\./\.\./backend/([^"]+)"\)')
CONST_BLOCK_RE = re.compile(r'const\s+[A-Z0-9_]+\s*:\s*&str\s*=\s*concat!\((.*?)\);', re.DOTALL)


class BackendBundleHygieneTests(unittest.TestCase):
    def test_all_rust_include_str_paths_exist(self):
        found_any = False
        for rs_file in sorted(RUST_SRC_DIR.glob("*.rs")):
            text = rs_file.read_text(encoding="utf-8")
            for rel in INCLUDE_RE.findall(text):
                found_any = True
                target = BACKEND_ROOT / rel
                self.assertTrue(target.is_file(), f"{rs_file.name} 引用了不存在的后端文件: backend/{rel}")
        self.assertTrue(found_any, "未扫描到任何 Rust include_str! 引用")

    def test_no_top_level_symbol_collisions_in_concat_bundles(self):
        for rs_file in sorted(RUST_SRC_DIR.glob("*.rs")):
            text = rs_file.read_text(encoding="utf-8")
            for block in CONST_BLOCK_RE.findall(text):
                rels = INCLUDE_RE.findall(block)
                if len(rels) < 2:
                    continue
                defs = defaultdict(list)
                for rel in rels:
                    tree = ast.parse((BACKEND_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
                    for node in tree.body:
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            defs[node.name].append(rel)
                collisions = {name: files for name, files in defs.items() if len(files) > 1}
                self.assertEqual(
                    collisions,
                    {},
                    f"{rs_file.name} 的 concat! 拼接包存在顶层符号覆盖冲突：{collisions}",
                )


if __name__ == "__main__":
    unittest.main()
