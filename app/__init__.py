from flask import Flask

from .auth import auth
from .views import pages


def create_app() -> Flask:
    """Create the Flask application and register its public pages."""
    app = Flask(__name__)
    app.register_blueprint(pages)
    app.register_blueprint(auth)
    return app
