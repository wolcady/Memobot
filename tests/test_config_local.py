"""config.local.yaml: config.yaml'ın yanında varsa üstüne yazılır; yoksa etkisiz."""
from data_agent.config import load_config


def test_local_override(tmp_path):
    (tmp_path / "config.yaml").write_text("storage:\n  raw_hot_days: 14\n", encoding="utf-8")
    assert load_config(str(tmp_path / "config.yaml")).storage.backup_dir is None
    (tmp_path / "config.local.yaml").write_text("storage:\n  backup_dir: 'H:\\\\BotBackup\\\\Kripto'\n", encoding="utf-8")
    c = load_config(str(tmp_path / "config.yaml"))
    assert c.storage.backup_dir.endswith("Kripto") and c.storage.raw_hot_days == 14
