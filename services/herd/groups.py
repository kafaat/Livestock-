"""Group movements preserve a single historical membership and anonymous balances."""
from uuid import uuid4

from services.herd.animals import _animal, insert_animal
from services.herd.store import SCOPE, expect_version, fail, utc


def state(s,gid,version,count,when):
    s.con.execute("INSERT INTO core_group_states (tenant_id,farm_id,group_id,version,counted_headcount,effective_at) VALUES (?,?,?,?,?,?)",
                  (*s.scope,gid,version,count,when))


def group(s, ident, body):
    when = s.past(body.effective_at)
    gid = str(uuid4())
    s.con.execute("INSERT INTO core_groups (id,tenant_id,farm_id,name,species) VALUES (?,?,?,?,?)",
                  (gid,*s.scope,body.name,body.species))
    state(s,gid,1,body.counted_headcount,when)
    return s.snapshot(gid,body.effective_at)


def advance(s,gid,expected,when,decrement=0):
    before = s.state(gid)
    expect_version(before,expected)
    if when < before["effective_at"]:
        fail("group_time_conflict","A subsequent group observation already exists.",409)
    count = before["counted_headcount"]
    if decrement and (count is None or count < decrement):
        fail("insufficient_count","Reconciliation exceeds the observed anonymous headcount.",409)
    state(s,gid,expected+1,None if count is None else count-decrement,when)


def membership(s,animal,gid,when):
    version = animal["version"] + 1
    s.con.execute(f"UPDATE animals SET version=? WHERE {SCOPE} AND id=?",(version,*s.scope,animal["id"]))
    s.con.execute("INSERT INTO core_memberships (tenant_id,farm_id,animal_id,animal_version,group_id,effective_at) VALUES (?,?,?,?,?,?)",
                  (*s.scope,animal["id"],version,gid,when))
    s.record("membership.changed", animal["id"], {"group_id":gid, "effective_at":when, "animal_version":version},
             when, version=version)


def move(s, gid, body):
    group_row = s.group(gid)
    animal = s.animal(body.animal_id)
    expect_version(animal,body.expected_animal_version)
    s.animal_time(animal,body.effective_at)
    when = utc(body.effective_at)
    if animal["species"] != group_row["species"] or animal["status"] != "active":
        fail("incompatible_membership","Animal species or lifecycle is incompatible with group membership.")
    previous = s.last_membership(body.animal_id)
    current_gid = previous["group_id"] if previous else None
    if current_gid != body.from_group_id or (previous and previous["effective_at"] >= when):
        fail("membership_conflict","The animal's membership or effective time has changed.",409)
    if body.direction == "leave":
        if gid != current_gid or body.expected_source_version != body.expected_version:
            fail("membership_conflict","Departure must name the current group and version.",409)
        target = None
    else:
        if gid == current_gid or (current_gid is None) != (body.expected_source_version is None):
            fail("membership_conflict","Verify the source group and its version.",409)
        if current_gid:
            advance(s,current_gid,body.expected_source_version,when)
        target = gid
    advance(s,gid,body.expected_version,when)
    membership(s,animal,target,when)
    return {**s.snapshot(gid,body.effective_at),"animal_id":animal["id"],"animal_version":animal["version"]+1}


def reconcile(s, gid, body):
    group_row = s.group(gid)
    when = s.past(body.effective_at)
    advance(s,gid,body.expected_version,when,len(body.animals))
    children = []
    for raw in body.animals:
        if raw.species != group_row["species"]:
            fail("species_mismatch","Reconciled animals must match the group species.")
        animal = insert_animal(s.con,s.p,raw,s.now)
        row = s.animal(animal["id"])
        s.animal_time(row, body.effective_at)
        membership(s,row,gid,when)
        children.append(_animal(s.animal(animal["id"])))
    return {**s.snapshot(gid,body.effective_at),"animals":children}


def headcount(s):
    animals = s.con.execute(f"SELECT COUNT(*) AS n FROM animals WHERE {SCOPE} AND status='active'",s.scope).fetchone()["n"]
    groups = s.con.execute(f"SELECT counted_headcount FROM (SELECT counted_headcount,ROW_NUMBER() OVER (PARTITION BY group_id ORDER BY version DESC) AS n FROM core_group_states WHERE {SCOPE}) AS states WHERE n=1",s.scope)
    counts = [row["counted_headcount"] for row in groups]
    counted = None if None in counts else sum(counts)
    return {"identified_headcount":animals,"counted_headcount":counted,"complete":counted is not None,
            "total_headcount":None if counted is None else animals+counted,"as_of":s.when}
