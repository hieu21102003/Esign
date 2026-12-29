"""CLI quản trị liên kết thủ công định danh OIDC (issuer, subject) -> users.id.

Ví dụ:
    python -m app.cli_link_identity --username lampt --issuer https://auth.smart-rail.vn/realms/smartrail --subject <sub>
    python -m app.cli_link_identity --username lampt --create-user --display-name "Lam PT" --email lampt@tecco1.vn --issuer https://auth.smart-rail.vn/realms/smartrail --subject <sub>
    python -m app.cli_link_identity --list
"""
from __future__ import annotations

import argparse
import sys

from sqlalchemy import select

from .audit import audit
from .config import Settings
from .models import User, UserIdentity, init_db, make_engine, make_session_factory


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Liên kết thủ công định danh OIDC (iss, sub) cho esign")
    p.add_argument("--list", action="store_true", help="Liệt kê toàn bộ bản ghi user_identities")
    p.add_argument("--unlink", action="store_true", help="Gỡ liên kết theo --issuer và --subject")
    p.add_argument("--issuer", default="", help="Public OIDC issuer URL")
    p.add_argument("--subject", default="", help="Claim `sub` từ Keycloak")
    p.add_argument("--user-id", type=int, default=None, help="ID người dùng hiện có trong bảng users")
    p.add_argument("--username", default="", help="Username trong bảng users")
    p.add_argument("--create-user", action="store_true", help="Tạo user SSO-only mới (password_hash=NULL) nếu chưa tồn tại")
    p.add_argument("--display-name", default="", help="Tên hiển thị khi dùng --create-user")
    p.add_argument("--email", default=None, help="Email khi dùng --create-user")
    p.add_argument("--role", choices=("user", "admin"), default="user", help="Role khởi tạo khi dùng --create-user")
    p.add_argument("--linked-by", default="cli-admin", help="Người thực hiện liên kết (ghi audit)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    st = Settings.from_env()
    engine = make_engine(st.db_url)
    init_db(engine)
    sf = make_session_factory(engine)
    db = sf()
    try:
        if args.list:
            rows = db.execute(
                select(UserIdentity, User.username, User.role)
                .join(User, User.id == UserIdentity.user_id)
                .order_by(UserIdentity.id)
            ).all()
            if not rows:
                print("(chưa có liên kết user_identities nào)")
                return 0
            for ident, uname, role in rows:
                print(
                    f"id={ident.id} user_id={ident.user_id} username={uname} role={role} "
                    f"iss={ident.issuer} sub={ident.subject} linked_by={ident.linked_by or '-'}"
                )
            return 0

        issuer = args.issuer.strip().rstrip("/")
        subject = args.subject.strip()
        if not issuer or not subject:
            print("Lỗi: cần cung cấp cả --issuer và --subject", file=sys.stderr)
            return 2

        if args.unlink:
            ident = db.scalar(
                select(UserIdentity).where(UserIdentity.issuer == issuer, UserIdentity.subject == subject)
            )
            if ident is None:
                print("Không tìm thấy liên kết cần gỡ.", file=sys.stderr)
                return 1
            user = db.get(User, ident.user_id)
            db.delete(ident)
            audit(
                db,
                "cli",
                "identity_unlinked",
                user=user,
                detail=f"by={args.linked_by}",
                metadata={"iss": issuer, "sub": subject, "linked_by": args.linked_by},
                commit=False,
            )
            db.commit()
            print(f"Đã gỡ liên kết user_id={ident.user_id} iss={issuer} sub={subject}")
            return 0

        user = None
        if args.user_id is not None:
            user = db.get(User, args.user_id)
        elif args.username.strip():
            uname = args.username.strip().lower()
            user = db.scalar(select(User).where(User.username == uname))
            if user is None and args.create_user:
                user = User(
                    username=uname,
                    display_name=args.display_name.strip() or uname,
                    email=(args.email.strip().lower() if args.email else None),
                    password_hash=None,
                    role=args.role,
                    is_active=True,
                )
                db.add(user)
                db.flush()
                print(f"Đã tạo user SSO-only mới: id={user.id} username={user.username}")
        if user is None:
            print("Lỗi: không tìm thấy user (dùng --user-id hoặc --username; hoặc thêm --create-user)", file=sys.stderr)
            return 1

        existing = db.scalar(
            select(UserIdentity).where(UserIdentity.issuer == issuer, UserIdentity.subject == subject)
        )
        if existing is not None:
            if existing.user_id == user.id:
                print(f"Liên kết đã tồn tại: id={existing.id} user_id={user.id} ({user.username})")
                return 0
            print(
                f"Lỗi: (iss, sub) đã được liên kết với user_id={existing.user_id}",
                file=sys.stderr,
            )
            return 1

        ident = UserIdentity(
            user_id=user.id,
            issuer=issuer,
            subject=subject,
            linked_by=args.linked_by,
        )
        db.add(ident)
        audit(
            db,
            "cli",
            "identity_linked",
            user=user,
            detail=f"by={args.linked_by}",
            metadata={"iss": issuer, "sub": subject, "linked_by": args.linked_by},
            commit=False,
        )
        db.commit()
        print(f"Đã liên kết thành công: user_id={user.id} username={user.username} iss={issuer} sub={subject}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
