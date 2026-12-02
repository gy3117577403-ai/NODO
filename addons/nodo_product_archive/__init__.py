from . import models
from . import controllers


def post_init_hook(env):
    env['nodo.product.archive']._index_history()
