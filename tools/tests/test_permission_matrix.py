"""权限矩阵命令行报告必须覆盖 full / admin 受保护路由与免费代表路由。"""
from tools import permission_matrix

# 免费白名单抽样：public 匿名可读，login 需登录但任何等级都可用。
FREE_PROBES = (
    ("/v2/config", "public"),
    ("/v2/legal", "public"),
    ("/account/me", "login"),
    ("/account/devices", "login"),
    ("/account/metadata-backups", "login"),
)


def test_permission_matrix_includes_admin_and_has_no_violations(capsys):
    assert permission_matrix.main() == 0
    out = capsys.readouterr().out
    assert "FULL" in out and "ADMIN" in out
    assert "完整版路由" in out and "管理员路由" in out
    assert "免费代表路由 5 条" in out
    assert "违反项：0" in out

    free_section = out.split("免费代表路由（", 1)[1]
    for path, kind in FREE_PROBES:
        line = next(ln for ln in free_section.splitlines()
                    if len(ln.split()) == 8 and ln.split()[1] == path)
        fields = line.split()
        # 字段顺序：METHOD PATH KIND 匿名 FREE FULL ADMIN 判定
        assert fields[-1] == "OK", line
        assert fields[2] == kind, line
        assert fields[3] == ("200" if kind == "public" else "401"), line
        # 管理员（以及完整版）在免费接口上同样不能被挡。
        assert fields[-2] == "200", line
        assert fields[-3] == "200", line
