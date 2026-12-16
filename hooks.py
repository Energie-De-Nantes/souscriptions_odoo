"""Post_init_hook — setup compta du chèque énergie (#170, ADR 0026)."""


def setup_cheque_energie_compta(env):
    """Délègue à `souscription.cheque_energie._setup_compta()` (#255)."""
    return env['souscription.cheque_energie']._setup_compta()
