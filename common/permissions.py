"""Public role/permission contract; the Access service remains the authority."""
READS = {'herd.read', 'operations.read', 'tracking.read', 'economics.read'}
ALL = READS | {'herd.write', 'operations.write', 'tracking.write', 'economics.write', 'health.read', 'health.write','sharing.manage','shared.read','shared.execute'}
ROLE_PERMISSIONS = {
    'owner': set(ALL), 'manager': set(ALL),
    'operator': READS | {'herd.write', 'operations.write', 'tracking.write'},
    'viewer': set(READS),
    'veterinarian': {'herd.read', 'herd.write', 'health.read', 'health.write', 'tracking.read'},
    'nutritionist': {'herd.read', 'operations.read', 'operations.write', 'economics.read', 'tracking.read'},
    'storekeeper': {'herd.read', 'operations.read', 'operations.write'},
    'accountant': {'herd.read', 'operations.read', 'economics.read', 'economics.write'},
    'collaborator': {'shared.read','shared.execute'},
}
BASE_ROLES = {'owner', 'manager', 'operator', 'viewer'}

