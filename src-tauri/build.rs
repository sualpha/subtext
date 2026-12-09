use std::path::Path;

fn watch_python_tree(dir: &Path) {
    println!("cargo:rerun-if-changed={}", dir.display());
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let p = entry.path();
        if p.is_dir() {
            if p.file_name().is_some_and(|name| name != "__pycache__" && name != "tests") {
                watch_python_tree(&p);
            }
        } else if p.extension().is_some_and(|ext| ext == "py") {
            println!("cargo:rerun-if-changed={}", p.display());
        }
    }
}

fn main() {
    watch_python_tree(Path::new("../backend"));
    tauri_build::build();
}
