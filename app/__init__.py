from flask import Flask

from .auth import auth
from .config import load_configuration
from .supabase_client import init_supabase
from .views import pages
from .wastematch.snap import snap


def create_app() -> Flask:
    """Create the Flask application and register its routes."""
    app = Flask(__name__)
    load_configuration(app)
    init_supabase(app)
    app.register_blueprint(pages)
    app.register_blueprint(auth)
    app.register_blueprint(snap)
    return app
