import os
import re
import unittest
from unittest.mock import patch

from sqlalchemy import inspect
from werkzeug.security import check_password_hash

from app import app, _get_database_url
from extensions import db
from models import CartItem, Product, User
from utils import setup_store


class BookstallTests(unittest.TestCase):
    @staticmethod
    def csrf_token(client):
        response = client.get('/login')
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', response.data)
        if not match:
            raise AssertionError("CSRF token was not rendered in the login form")
        return match.group(1).decode()

    def test_database_url_prefers_direct_connection_variables(self):
        configured = {
            'POSTGRES_URL': 'postgres://pooled',
            'DATABASE_URL_UNPOOLED': 'postgres://direct',
        }
        self.assertEqual(_get_database_url(configured), 'postgres://direct')

    def test_database_url_supports_common_provider_variable(self):
        configured = {'DATABASE_URL': 'postgresql://provider'}
        self.assertEqual(_get_database_url(configured), 'postgresql://provider')

    @classmethod
    def setUpClass(cls):
        app.config.update(
            TESTING=True,
            SECRET_KEY="test-secret-key",
            SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
        )
        with app.app_context():
            db.create_all()

    def setUp(self):
        with app.app_context():
            db.drop_all()
            db.create_all()

    def tearDown(self):
        with app.app_context():
            db.session.remove()
            db.drop_all()

    def test_setup_store_creates_only_configured_admin(self):
        with app.app_context():
            setup_store("a-strong-test-password")
            admin = User.query.filter_by(username="admin").one()
            self.assertEqual(admin.role, "admin")
            self.assertTrue(check_password_hash(admin.password, "a-strong-test-password"))
            self.assertIsNone(User.query.filter_by(username="alice").first())

    def test_setup_store_rejects_short_password(self):
        with app.app_context():
            with self.assertRaises(ValueError):
                setup_store("short")

    def test_setup_rejects_short_password_before_creating_tables(self):
        client = app.test_client()
        with app.app_context():
            tables_before = inspect(db.engine).get_table_names()
        with patch.dict(os.environ, {
            "SETUP_TOKEN": "test-setup-token",
            "INITIAL_ADMIN_PASSWORD": "too-short",
        }), patch("app._get_database_url", return_value="postgresql://configured"):
            response = client.get("/setup?token=test-setup-token")

        self.assertEqual(response.status_code, 400)
        with app.app_context():
            self.assertEqual(inspect(db.engine).get_table_names(), tables_before)

    def test_registration_recovers_after_duplicate_username(self):
        with app.app_context():
            db.session.add(User(username="taken", password="hash", role="customer"))
            db.session.commit()

        client = app.test_client()
        token = self.csrf_token(client)
        duplicate = client.post("/register", data={
            "_csrf_token": token, "username": "taken", "password": "first-password"
        })
        self.assertEqual(duplicate.status_code, 200)

        valid = client.post("/register", data={
            "_csrf_token": token, "username": "new-customer", "password": "second-password"
        })
        self.assertEqual(valid.status_code, 302)
        self.assertEqual(valid.headers["Location"], "/login")

        with app.app_context():
            self.assertIsNotNone(User.query.filter_by(username="new-customer").first())

    def test_post_without_csrf_token_is_rejected(self):
        response = app.test_client().post('/register', data={
            "username": "blocked", "password": "some-password"
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"CSRF token", response.data)

    def test_customer_cannot_remove_another_users_cart_item(self):
        with app.app_context():
            owner = User(username="owner", password="hash", role="customer")
            other = User(username="other", password="hash", role="customer")
            product = Product(name="Python Book", category="Education", price=20, stock_quantity=5)
            db.session.add_all([owner, other, product])
            db.session.flush()
            cart_item = CartItem(user_id=owner.id, product_id=product.id, quantity=1)
            db.session.add(cart_item)
            db.session.commit()
            cart_item_id = cart_item.id
            other_id = other.id

        client = app.test_client()
        with client.session_transaction() as session:
            session.update(user_id=other_id, username="other", role="customer")
        token = self.csrf_token(client)
        response = client.post(f"/remove_from_cart/{cart_item_id}", data={"_csrf_token": token})
        self.assertEqual(response.status_code, 404)

        with app.app_context():
            self.assertIsNotNone(db.session.get(CartItem, cart_item_id))


if __name__ == "__main__":
    unittest.main()
