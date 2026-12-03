"""Busca VMs Always Free até preencher a franquia, com tentativas limitadas e proteção de cota."""
import os
import random
import sys
import time
import uuid
from dataclasses import dataclass

import oci

A1 = "VM.Standard.A1.Flex"
MICRO = "VM.Standard.E2.1.Micro"
NAME = "instance-hunter"
OLD_NAME = "instance-hunter-12gb"
TAG = "oci-instance-hunter"
BOOT_GB = 50
MAX_CORES = 2
MAX_MEMORY = 12
MAX_STORAGE = 200
DEAD = {"TERMINATED", "TERMINATING"}
PENDING = {"PROVISIONING", "CREATING", "STARTING", "MOVING", "TERMINATING"}


@dataclass(frozen=True)
class Profile:
    shape: str
    cores: int
    memory: int


def profiles(allow_micro=False):
    result = [Profile(A1, 2, 12), Profile(A1, 1, 6), Profile(A1, 1, 4)]
    if allow_micro:
        result.append(Profile(MICRO, 1, 1))
    return result


def remaining_profiles(usage, allow_micro=True):
    cores, memory, micro, storage = usage
    if storage + BOOT_GB > MAX_STORAGE:
        return []
    result = []
    free_cores = int(MAX_CORES - cores)
    free_mem = int(MAX_MEMORY - memory)
    if free_cores >= 2 and free_mem >= 2:
        result.append(Profile(A1, 2, free_mem))
    if free_cores >= 1 and free_mem >= 1:
        # Com uma ARM existente, aproveite primeiro toda a RAM restante.
        first = min(6, free_mem) if free_cores >= 2 else free_mem
        result.append(Profile(A1, 1, first))
        if first > 4:
            result.append(Profile(A1, 1, 4))
    if allow_micro and micro < 2:
        result.append(Profile(MICRO, 1, 1))
    return result


def eligible(p, cores, memory, micro, storage):
    if storage + BOOT_GB > MAX_STORAGE:
        return False
    if p.shape == A1:
        return cores + p.cores <= MAX_CORES and memory + p.memory <= MAX_MEMORY
    return p.shape == MICRO and micro < 2


def classify(error):
    if error.status == 429 or error.code == "TooManyRequests":
        return "throttle"
    if error.status >= 500 and "out of host capacity" in error.message.lower():
        return "capacity"
    if error.code in {"LimitExceeded", "QuotaExceeded"}:
        return "quota"
    return "fatal"


def delay(kind, streak, minimum, retry_after=0):
    if kind == "throttle":
        return max(retry_after, min(900, max(120, minimum) * 2 ** min(streak - 1, 3)))
    return max(minimum, 90)


def all_rows(method, *args, **kwargs):
    return oci.pagination.list_call_get_all_results(method, *args, **kwargs).data


def log(message):
    print(message, flush=True)


class Hunter:
    def __init__(self):
        required = ("OCI_USER", "OCI_PRIVATE_KEY", "OCI_FINGERPRINT", "OCI_TENANCY",
                    "OCI_COMPARTMENT", "OCI_SUBNET_ID", "SSH_PUBLIC_KEY")
        missing = [key for key in required if not os.getenv(key)]
        if missing:
            raise RuntimeError("Secrets ausentes: " + ", ".join(missing))
        self.config = dict(user=os.environ["OCI_USER"], key_content=os.environ["OCI_PRIVATE_KEY"],
                           fingerprint=os.environ["OCI_FINGERPRINT"], tenancy=os.environ["OCI_TENANCY"],
                           region=os.getenv("OCI_REGION") or "sa-saopaulo-1")
        oci.config.validate_config(self.config)
        self.root = self.config["tenancy"]
        self.compartment = os.environ["OCI_COMPARTMENT"]
        self.subnet = os.environ["OCI_SUBNET_ID"]
        self.ssh = os.environ["SSH_PUBLIC_KEY"]
        self.minimum = max(60, int(os.getenv("SLEEP_SECONDS", "90")))
        self.runtime = min(21000, max(1, int(os.getenv("MAX_RUNTIME_SECONDS", "21000"))))
        self.allow_micro = os.getenv("ALLOW_MICRO", "true").lower() == "true"
        opts = dict(retry_strategy=oci.retry.NoneRetryStrategy(), timeout=(10, 40))
        self.compute = oci.core.ComputeClient(self.config, **opts)
        self.identity = oci.identity.IdentityClient(self.config, **opts)
        self.storage = oci.core.BlockstorageClient(self.config, **opts)
        self.network = oci.core.VirtualNetworkClient(self.config, **opts)
        self.limits = oci.limits.LimitsClient(self.config, **opts)

    def setup(self):
        subscriptions = all_rows(self.identity.list_region_subscriptions, self.root)
        if not any(r.is_home_region and r.region_name == self.config["region"] for r in subscriptions):
            raise RuntimeError("A região configurada não é a home region; criação bloqueada.")
        self.ads = [a.name for a in all_rows(self.identity.list_availability_domains, self.root)]
        subnet = self.network.get_subnet(self.subnet).data
        if subnet.prohibit_public_ip_on_vnic:
            raise RuntimeError("Subnet não permite IP público.")
        self.target_ads = [ad for ad in self.ads if not subnet.availability_domain or ad == subnet.availability_domain]
        if not self.target_ads:
            raise RuntimeError("Nenhum domínio compatível com a subnet.")
        self.images = {}
        self.available_shapes = {}
        for ad in self.target_ads:
            shapes = all_rows(self.compute.list_shapes, self.compartment, availability_domain=ad)
            self.available_shapes[ad] = {s.shape for s in shapes
                if s.shape in {A1, MICRO} and s.billing_type in {"ALWAYS_FREE", "LIMITED_FREE"}}
        for shape in {p.shape for p in profiles(self.allow_micro)}:
            if not any(shape in shapes for shapes in self.available_shapes.values()):
                continue
            images = all_rows(self.compute.list_images, self.compartment,
                              operating_system="Canonical Ubuntu", operating_system_version="22.04",
                              shape=shape, sort_by="TIMECREATED", sort_order="DESC")
            # Somente imagens de plataforma, sem listagem Marketplace ou imagem personalizada.
            platform = [im for im in images if not im.compartment_id
                        and im.display_name.startswith("Canonical-Ubuntu-22.04")
                        and getattr(im, "listing_type", None) in (None, "NONE")]
            if platform:
                self.images[shape] = platform[0].id
            else:
                log(f"Sem imagem de plataforma elegível para {shape}.")
        if not self.images:
            raise RuntimeError("Nenhuma imagem/shape gratuito validado.")

    def inventory(self):
        compartments = all_rows(self.identity.list_compartments, self.root,
                                compartment_id_in_subtree=True, access_level="ANY")
        ids = {self.root, self.compartment} | {c.id for c in compartments if c.lifecycle_state != "DELETED"}
        instances = []
        volumes = {}
        for cid in sorted(ids):
            instances.extend(i for i in all_rows(self.compute.list_instances, cid)
                             if i.lifecycle_state != "TERMINATED")
            for v in all_rows(self.storage.list_volumes, compartment_id=cid):
                if v.lifecycle_state != "TERMINATED":
                    volumes[v.id] = v.size_in_gbs
            for ad in self.ads:
                for v in all_rows(self.storage.list_boot_volumes, compartment_id=cid, availability_domain=ad):
                    if v.lifecycle_state != "TERMINATED":
                        volumes[v.id] = v.size_in_gbs
        # Não criar enquanto houver provisionamento em andamento: o volume
        # correspondente pode ainda não aparecer no inventário.
        if any(i.shape in {A1, MICRO} and i.lifecycle_state in PENDING for i in instances):
            raise RuntimeError("Provisionamento pendente; aguarde o próximo ciclo.")
        cores = memory = micro = 0
        for ad in self.ads:
            # Os limites A1 incluem consumo de outros compartimentos e Container Instances.
            def used(name):
                r = self.limits.get_resource_availability(
                    "compute", name, self.root, availability_domain=ad).data
                v = r.fractional_usage if r.fractional_usage is not None else r.used
                if v is None or v < 0:
                    raise RuntimeError("Não foi possível verificar uso de " + name)
                return v
            cores += used("standard-a1-core-count")
            memory += used("standard-a1-memory-count")
            if self.allow_micro:
                micro += used("standard-e2-micro-core-count")
        # Conte também máquinas paradas, mesmo se o contador do serviço não as incluir.
        arms = [i for i in instances if i.shape == A1]
        cores = max(cores, sum(i.shape_config.ocpus for i in arms))
        memory = max(memory, sum(i.shape_config.memory_in_gbs for i in arms))
        micro = max(micro, sum(i.shape == MICRO for i in instances))
        storage = sum(volumes.values())
        log(f"Uso regional: ARM {cores} OCPUs/{memory} GB; Micro {micro}; volumes {storage} GB.")
        return {i.id for i in instances}, (cores, memory, micro, storage)

    def launch(self, p, ad):
        m = oci.core.models
        kwargs = dict(compartment_id=self.compartment, availability_domain=ad, shape=p.shape,
                      display_name=f"{NAME}-{'arm' if p.shape == A1 else 'amd'}-{uuid.uuid4().hex[:8]}",
                      freeform_tags={"managed-by": TAG},
                      create_vnic_details=m.CreateVnicDetails(subnet_id=self.subnet, assign_public_ip=True),
                      source_details=m.InstanceSourceViaImageDetails(
                          image_id=self.images[p.shape], boot_volume_size_in_gbs=BOOT_GB,
                          boot_volume_vpus_per_gb=10),
                      metadata={"ssh_authorized_keys": self.ssh})
        if p.shape == A1:
            kwargs["shape_config"] = m.LaunchInstanceShapeConfigDetails(ocpus=p.cores, memory_in_gbs=p.memory)
        return self.compute.launch_instance(m.LaunchInstanceDetails(**kwargs),
                                            opc_retry_token=str(uuid.uuid4())).data

    def run(self):
        deadline = time.monotonic() + self.runtime
        self.setup()
        streak = attempts = index = created = 0
        last_inventory = -float("inf")
        blocked = set()
        # Uma reserva local só é liberada quando a VM e seu volume aparecem
        # no inventário OCI. Se não for possível reconciliar, pare com segurança.
        reservation = None
        while time.monotonic() < deadline:
            p = ad = None
            try:
                if time.monotonic() - last_inventory >= 900:
                    instance_ids, usage = self.inventory()
                    if reservation:
                        new_id, previous_storage = reservation
                        if new_id not in instance_ids or usage[3] < previous_storage + BOOT_GB:
                            log("Inventário ainda não reflete a última criação; nenhuma nova VM neste ciclo.")
                            return 2
                        reservation = None
                    last_inventory = time.monotonic()
                desired = remaining_profiles(usage, self.allow_micro)
                if not desired:
                    log(f"Franquia preenchida ou sem espaço para outro boot de {BOOT_GB} GB. Novas VMs: {created}.")
                    return 0
                choices = [(profile, domain) for profile in desired for domain in self.target_ads
                           if profile.shape in self.images
                           and profile.shape in self.available_shapes[domain]
                           and eligible(profile, *usage)
                           and (profile, domain) not in blocked]
                if not choices:
                    log("Há franquia restante, mas nenhuma opção validada ou permitida neste ciclo.")
                    return 2
                p, ad = choices[index % len(choices)]
                attempts += 1
                log(f"Tentativa {attempts}: {p.shape} | {p.cores} OCPU | {p.memory} GB | {ad}")
                instance = self.launch(p, ad)
                log(f"Pedido aceito: {instance.id}. Confirmando estado antes de novas criações.")
                try:
                    end = min(deadline, time.monotonic() + 240)
                    while time.monotonic() < end:
                        state = self.compute.get_instance(instance.id).data.lifecycle_state
                        if state == "RUNNING":
                            break
                        if state in DEAD or state == "STOPPED":
                            log(f"Estado {state}; encerrando para reconciliar no próximo ciclo.")
                            return 2
                        time.sleep(15)
                    else:
                        log("Provisionamento pendente; nenhuma nova criação neste ciclo.")
                        return 2
                except Exception:
                    log("Pedido aceito, mas não foi possível confirmar RUNNING.")
                    return 2
                created += 1
                log(f"SUCESSO: instância RUNNING. Total criado neste ciclo: {created}. Continuando a busca.")
                reservation = (instance.id, usage[3])
                last_inventory = -float("inf")
                index = streak = 0
                blocked.clear()
                # Evita consultar o inventário imediatamente após o provisionamento.
                time.sleep(max(0, min(60, deadline - time.monotonic())))
                continue
            except oci.exceptions.ServiceError as e:
                kind = classify(e)
                log(f"OCI {e.status} {e.code}: {kind}")
                if kind == "fatal":
                    log("Erro não recuperável ou resultado incerto. Encerrando para evitar duplicatas.")
                    return 1
                if kind == "quota":
                    if p is None:
                        return 1
                    blocked.add((p, ad))
                    last_inventory = -float("inf")
                if kind == "throttle":
                    streak += 1
                    try:
                        retry_after = int((e.headers or {}).get("retry-after", 0))
                    except (ValueError, TypeError):
                        retry_after = 0
                    pause = delay(kind, streak, self.minimum, retry_after)
                else:
                    if kind == "capacity":
                        index += 1
                    pause = delay(kind, streak, self.minimum)
                pause += random.uniform(0, 15)
                log(f"Aguardando {pause:.0f}s antes da próxima tentativa.")
                time.sleep(max(0, min(pause, deadline - time.monotonic())))
        log(f"Ciclo encerrado: {attempts} tentativas, {created} novas VMs RUNNING; busca continua no próximo agendamento.")
        # Esgotar o tempo de busca é um resultado normal, mesmo sem novas VMs.
        return 0


def main():
    try:
        return Hunter().run()
    except Exception as e:
        log(f"Execução interrompida com segurança: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
