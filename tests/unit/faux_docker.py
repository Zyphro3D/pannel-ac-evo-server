"""Faux Docker des tests de surveillance : conteneurs en mémoire, appels notés."""


class Conteneur:
    def __init__(self, name, status="running", boom=None):
        self.name, self.status, self.calls, self.boom, self.attrs, self.id = name, status, [], boom, {}, name

    def reload(self):
        pass

    def remove(self, force=False):
        self.calls.append("remove")

    def start(self):
        self.calls.append("start")
        self.status = "running"

    def stop(self, timeout=0):
        if self.boom:
            raise self.boom
        self.calls.append("stop")
        self.status = "exited"

    def restart(self, timeout=0):
        if self.boom:
            raise self.boom
        self.calls.append("restart")
        self.status = "running"


class Client:
    def __init__(self, *conteneurs):
        self.cs = {c.name: c for c in conteneurs}
        self.containers = self

    def get(self, name):
        if name not in self.cs:
            import docker
            raise docker.errors.NotFound(name)
        return self.cs[name]
