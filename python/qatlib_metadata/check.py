"""Release-facing validation always uses the shared validator."""
from .schema import validate_tree
def check(root,expected,registry):
    if registry is None:raise ValueError("actual compiled registry required")
    findings=validate_tree(root,expected,registry)
    return {"valid":not findings,"findings":[f.__dict__ for f in findings]}
