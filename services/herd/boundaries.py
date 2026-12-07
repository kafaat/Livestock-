"""Dated administrative pasture polygons. Never used to operate a device."""
from decimal import Decimal
import json
from uuid import uuid4

from services.herd.store import SCOPE, expect_version, fail, utc


def orient(a,b,c):
    return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])


def intersects(a,b,c,d):
    for axis in (0,1):
        if max(a[axis],b[axis])<min(c[axis],d[axis]) or max(c[axis],d[axis])<min(a[axis],b[axis]):
            return False
    return orient(a,b,c)*orient(a,b,d)<=0 and orient(c,d,a)*orient(c,d,b)<=0


def validate_ring(ring):
    # Fixed-point arithmetic keeps coincident vertices and intersections exact.
    scale = 10**7
    pts = [(int(Decimal(lon)*scale),int(Decimal(lat)*scale)) for lon,lat in ring]
    if any(abs(x)>180*scale or abs(y)>=90*scale for x,y in pts):
        fail("invalid_coordinates","Coordinates must be WGS84 longitude/latitude strictly away from the poles.")
    if pts[0]!=pts[-1] or len(set(pts[:-1]))!=len(pts)-1:
        fail("invalid_ring","A ring must close explicitly and use distinct vertices.")
    if max(x for x,y in pts)-min(x for x,y in pts)>=180*scale:
        fail("unsupported_extent","Dateline-spanning and hemispheric polygons need a different geometry model.")
    edges = list(zip(pts,pts[1:]))
    if sum(a[0]*b[1]-a[1]*b[0] for a,b in edges)==0:
        fail("degenerate_ring","A polygon must enclose a nonzero area.")
    for i,(a,b) in enumerate(edges):
        for j in range(i+2,len(edges)):
            if (i,j)!=(0,len(edges)-1) and intersects(a,b,*edges[j]):
                fail("self_intersecting_ring","Pasture boundary must be a simple polygon.")


def create(s,ident,body):
    s.past(body.effective_at)
    validate_ring(body.ring)
    boundary_id = str(uuid4())
    data = {**body.model_dump(),"boundary_id":boundary_id,"reason":None,"crs":"EPSG:4326"}
    return s.record("boundaries",boundary_id,data,body.effective_at,record_id=boundary_id)


def revise(s,ident,body):
    initial = s.fact("boundaries",ident)
    if initial["boundary_id"]!=ident:
        fail("boundary_not_found","Use the stable boundary identity.",404)
    previous = s.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='boundaries' AND subject_id=? ORDER BY occurred_at DESC LIMIT 1",
                             (*s.scope,ident)).fetchone()
    previous = json.loads(previous["result_json"])
    expect_version(previous,body.expected_version)
    when = s.past(body.effective_at)
    if when<=utc(previous["effective_at"]):
        fail("boundary_time_conflict","New versions require a later effective time.",409)
    validate_ring(body.ring)
    data = {**body.model_dump(exclude={"expected_version"}),"name":initial["name"],"boundary_id":ident,"crs":"EPSG:4326"}
    return s.record("boundaries",ident,data,body.effective_at,version=previous["version"]+1)


def validate_plan(s,body):
    if (body.boundary_id is None)!=(body.boundary_version is None):
        fail("boundary_reference_incomplete","Boundary identity and version must be supplied together.")
    if body.boundary_id:
        s.fact("boundaries",body.boundary_id)
        row = s.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='boundaries' AND subject_id=? AND occurred_at<=? ORDER BY occurred_at DESC LIMIT 1",
                            (*s.scope,body.boundary_id,utc(body.starts_at))).fetchone()
        if not row or json.loads(row["result_json"])["version"]!=body.boundary_version:
            fail("boundary_version_mismatch","Referenced boundary version was not effective at plan start.")


def list_latest(s,limit,offset):
    rows = s.con.execute(f"SELECT result_json FROM (SELECT result_json,subject_id,ROW_NUMBER() OVER (PARTITION BY subject_id ORDER BY occurred_at DESC) AS position FROM core_facts WHERE {SCOPE} AND kind='boundaries') AS ranked WHERE position=1 ORDER BY subject_id LIMIT ? OFFSET ?",(*s.scope,limit,offset))
    return [json.loads(row["result_json"]) for row in rows]


def at_time(s, ident, at):
    """Return the immutable fact effective at the requested time in this scope.

    Version intervals start inclusively and end at the next revision. The
    caller supplies a stable boundary identity, never an arbitrary fact ID.
    """
    initial = s.fact("boundaries", ident)
    if initial["boundary_id"] != ident:
        fail("boundary_not_found", "Use the stable boundary identity.", 404)
    row = s.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='boundaries' "
                        "AND subject_id=? AND occurred_at<=? ORDER BY occurred_at DESC LIMIT 1",
                        (*s.scope, ident, utc(at))).fetchone()
    if row is None:
        fail("boundary_not_effective", "No boundary version was effective at that time.", 404)
    return json.loads(row["result_json"])
