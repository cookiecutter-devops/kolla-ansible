#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import json
import shlex
import subprocess
import sys


def die(message):
    sys.stderr.write(str(message) + "\n")
    sys.exit(1)


class Inspector(object):

    def __init__(
            self,
            container=None,
            no_name=False,
            use_volume_id=False,
            pretty=False,
            no_labels=False,
    ):
        self.container = container
        self.no_name = no_name
        self.no_labels = no_labels
        self.use_volume_id = use_volume_id
        self.pretty = pretty

        self.container_facts = None
        self.image_facts = None
        self.options = []

    def inspect(self):
        try:
            output = subprocess.check_output(
                ["docker", "container", "inspect", self.container],
                stderr=subprocess.STDOUT,
            )
            self.container_facts = json.loads(
                output.decode("utf-8", "strict")
            )

            image_hash = self.get_container_fact("Image")

            output = subprocess.check_output(
                ["docker", "image", "inspect", image_hash],
                stderr=subprocess.STDOUT,
            )
            self.image_facts = json.loads(
                output.decode("utf-8", "strict")
            )

        except subprocess.CalledProcessError as exc:
            output = exc.output or b""
            if b"No such container" in output:
                die("No such container {}".format(self.container))
            die("docker inspect failed: {}".format(output.decode(
                "utf-8", "replace"
            )))

        except OSError as exc:
            if exc.errno == 2:
                die("docker command not found")
            die("failed to execute docker: {}".format(exc))

        except ValueError as exc:
            die("invalid docker inspect output: {}".format(exc))

    def set_container_facts(self, raw_json):
        try:
            if isinstance(raw_json, bytes):
                raw_json = raw_json.decode("utf-8", "strict")
            self.container_facts = json.loads(raw_json)
        except ValueError as exc:
            die("invalid JSON input: {}".format(exc))

    def get_container_fact(self, path):
        return self.get_fact(path, self.container_facts[0])

    def get_image_fact(self, path):
        if self.image_facts:
            return self.get_fact(path, self.image_facts[0])
        return None

    def get_fact(self, path, value):
        for part in path.split("."):
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value

    def multi_option(self, path, option):
        container_values = self.get_container_fact(path) or []
        image_values = self.get_image_fact(path) or []

        for value in container_values:
            # 镜像中已经存在的参数，不重复输出
            if value not in image_values:
                self.options.append(
                    "--{}={}".format(option, shlex.quote(str(value)))
                )

    def parse_hostname(self):
        hostname = self.get_container_fact("Config.Hostname")
        if hostname:
            self.options.append(
                "--hostname={}".format(shlex.quote(str(hostname)))
            )

    def parse_user(self):
        user = self.get_container_fact("Config.User")
        if user:
            self.options.append("--user={}".format(shlex.quote(str(user))))

    def parse_macaddress(self):
        mac_address = (
                self.get_container_fact("Config.MacAddress")
                or self.get_container_fact("NetworkSettings.MacAddress")
        )

        if mac_address:
            self.options.append(
                "--mac-address={}".format(mac_address)
            )

    def parse_ipv6(self):
        networks = (
                self.get_container_fact("NetworkSettings.Networks") or {}
        )

        for network in networks.values():
            if not network:
                continue

            ipam_config = network.get("IPAMConfig")
            if ipam_config and ipam_config.get("IPv6Address"):
                self.options.append(
                    "--ip6={}".format(ipam_config["IPv6Address"])
                )
                break

    def parse_ports(self):
        ports = dict(
            self.get_container_fact("NetworkSettings.Ports") or {}
        )

        host_bindings = (
                self.get_container_fact("HostConfig.PortBindings") or {}
        )
        ports.update(host_bindings)

        for port_spec, host_options in ports.items():
            container_port, protocol = port_spec.split("/", 1)

            protocol_part = ""
            if protocol != "tcp":
                protocol_part = "/{}".format(protocol)

            if host_options is None:
                self.options.append(
                    "--expose={}{}".format(
                        container_port,
                        protocol_part,
                    )
                )
                continue

            for host in host_options:
                host_ip = host.get("HostIp", "")
                host_port = host.get("HostPort", "")

                host_ip_part = ""
                if host_ip not in ("", "0.0.0.0", "::"):
                    host_ip_part = "{}:".format(host_ip)

                host_port_part = ""
                if host_port not in ("", "0"):
                    host_port_part = "{}:".format(host_port)

                option = "-p {}{}{}{}".format(
                    host_ip_part,
                    host_port_part,
                    container_port,
                    protocol_part,
                )

                if option not in self.options:
                    self.options.append(option)

    def parse_volumes(self):
        mounts = self.get_container_fact("Mounts") or []

        for mount in mounts:
            if mount.get("Type") == "volume":
                if self.use_volume_id:
                    volume = "{}:{}".format(
                        mount.get("Name", ""),
                        mount.get("Destination", ""),
                    )
                else:
                    volume = mount.get("Destination", "")
            else:
                volume = "{}:{}".format(
                    mount.get("Source", ""),
                    mount.get("Destination", ""),
                )

            if not mount.get("RW", True):
                volume += ":ro"

            self.options.append(
                "--volume {}".format(shlex.quote(volume))
            )

    def parse_links(self):
        links = self.get_container_fact("HostConfig.Links") or []
        link_options = set()

        for link in links:
            parts = link.split(":")
            if len(parts) != 2:
                continue

            src, dst = parts
            src = src.split("/")[-1]
            dst = dst.split("/")[-1]

            if src != dst:
                link_options.add(
                    "--link {}:{}".format(src, dst)
                )
            else:
                link_options.add("--link {}".format(src))

        self.options.extend(sorted(link_options))

    def parse_pid(self):
        mode = self.get_container_fact("HostConfig.PidMode")
        if mode:
            self.options.append(
                "--pid={}".format(shlex.quote(str(mode)))
            )

    def parse_cpuset(self):
        cpus = self.get_container_fact("HostConfig.CpusetCpus")
        if cpus:
            self.options.append("--cpuset-cpus={}".format(cpus))

        mems = self.get_container_fact("HostConfig.CpusetMems")
        if mems:
            self.options.append("--cpuset-mems={}".format(mems))

    def parse_restart(self):
        name = self.get_container_fact(
            "HostConfig.RestartPolicy.Name"
        )

        if not name or name == "no":
            return

        if name == "on-failure":
            retries = self.get_container_fact(
                "HostConfig.RestartPolicy.MaximumRetryCount"
            )
            if retries and retries > 0:
                name = "{}:{}".format(name, retries)

        self.options.append("--restart={}".format(name))

    def parse_devices(self):
        devices = self.get_container_fact("HostConfig.Devices") or []
        device_options = set()

        for device in devices:
            host = device.get("PathOnHost")
            container = device.get("PathInContainer")
            permissions = device.get("CgroupPermissions", "rwm")

            spec = "{}:{}".format(host, container)
            if permissions != "rwm":
                spec += ":{}".format(permissions)

            device_options.add(
                "--device {}".format(shlex.quote(spec))
            )

        self.options.extend(sorted(device_options))

    def parse_labels(self):
        path = "Config.Labels"
        container_labels = self.get_container_fact(path) or {}
        image_labels = self.get_image_fact(path) or {}

        label_options = set()

        for key, value in container_labels.items():
            if image_labels.get(key) == value:
                continue

            label = "{}={}".format(key, value)
            label_options.add(
                "--label={}".format(shlex.quote(label))
            )

        self.options.extend(sorted(label_options))

    def parse_log(self):
        log_type = self.get_container_fact(
            "HostConfig.LogConfig.Type"
        )
        log_config = self.get_container_fact(
            "HostConfig.LogConfig.Config"
        ) or {}

        if log_type and log_type != "json-file":
            self.options.append(
                "--log-driver={}".format(log_type)
            )

        for key, value in log_config.items():
            self.options.append(
                "--log-opt {}={}".format(key, value)
            )

    def parse_extra_hosts(self):
        hosts = self.get_container_fact(
            "HostConfig.ExtraHosts"
        ) or []

        for host in hosts:
            self.options.append(
                "--add-host {}".format(shlex.quote(host))
            )

    def parse_workdir(self):
        workdir = self.get_container_fact("Config.WorkingDir")
        if workdir:
            self.options.append(
                "--workdir={}".format(shlex.quote(workdir))
            )

    def parse_runtime(self):
        runtime = self.get_container_fact("HostConfig.Runtime")
        if runtime:
            self.options.append("--runtime={}".format(runtime))

    def parse_shm_size(self):
        size = self.get_container_fact("HostConfig.ShmSize")
        if size:
            self.options.append("--shm-size={}".format(size))

    def parse_memory(self):
        memory = self.get_container_fact("HostConfig.Memory")
        if memory:
            self.options.append("--memory={}".format(memory))

    def parse_memory_reservation(self):
        memory = self.get_container_fact(
            "HostConfig.MemoryReservation"
        )
        if memory:
            self.options.append(
                "--memory-reservation={}".format(memory)
            )

    def parse_entrypoint(self):
        entrypoint = self.get_container_fact("Config.Entrypoint") or []
        image_entrypoint = (
                self.get_image_fact("Config.Entrypoint") or []
        )

        if entrypoint and entrypoint != image_entrypoint:
            self.options.append(
                "--entrypoint {}".format(
                    shlex.quote(str(entrypoint[0]))
                )
            )

    def format_cli(self):
        self.options = []

        image = self.get_container_fact("Config.Image")
        name = self.get_container_fact("Name") or ""
        name = name.split("/")[-1]

        if not self.no_name:
            self.options.append(
                "--name={}".format(shlex.quote(name))
            )

        self.parse_hostname()
        self.parse_user()
        self.parse_macaddress()
        self.parse_ipv6()
        self.parse_pid()
        self.parse_cpuset()
        self.parse_entrypoint()
        self.parse_volumes()

        self.multi_option("Config.Env", "env")
        self.multi_option("HostConfig.VolumesFrom", "volumes-from")
        self.multi_option("HostConfig.CapAdd", "cap-add")
        self.multi_option("HostConfig.CapDrop", "cap-drop")
        self.multi_option("HostConfig.Dns", "dns")

        network_mode = self.get_container_fact(
            "HostConfig.NetworkMode"
        )
        if network_mode and network_mode != "default":
            self.options.append(
                "--network={}".format(
                    shlex.quote(network_mode)
                )
            )

        privileged = self.get_container_fact(
            "HostConfig.Privileged"
        )
        if privileged:
            self.options.append("--privileged")

        self.parse_workdir()
        self.parse_ports()
        self.parse_links()
        self.parse_restart()
        self.parse_devices()

        if not self.no_labels:
            self.parse_labels()

        self.parse_log()
        self.parse_extra_hosts()
        self.parse_runtime()
        self.parse_shm_size()
        self.parse_memory()
        self.parse_memory_reservation()

        attach_stdout = self.get_container_fact(
            "Config.AttachStdout"
        )
        if not attach_stdout:
            self.options.append("--detach=true")

        if self.get_container_fact("Config.Tty"):
            self.options.append("-t")

        if self.get_container_fact("HostConfig.AutoRemove"):
            self.options.append("--rm")

        parameters = list(self.options)
        parameters.append(shlex.quote(str(image)))

        command = self.get_container_fact("Config.Cmd") or []
        if command:
            parameters.extend(
                shlex.quote(str(item)) for item in command
            )

        if self.pretty:
            separator = " \\\n\t"
        else:
            separator = " "

        return "docker run {}".format(separator.join(parameters))


def build_parser():
    parser = argparse.ArgumentParser(description=("Show the docker run command for an existing container."))
    parser.add_argument("container", nargs="?", help="Docker container name or ID", )
    parser.add_argument("--no-name", action="store_true", help="Do not include container name in output", )
    parser.add_argument("--use-volume-id", action="store_true", help="Keep automatically assigned volume ID", )
    parser.add_argument("-p", "--pretty", action="store_true", help="Pretty-print the generated command", )
    parser.add_argument("-s", "--stdin", action="store_true", help="Read docker inspect JSON from stdin", )
    parser.add_argument("-l", "--no-labels", action="store_true", help="Do not include labels in output", )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if not args.container and not args.stdin:
        parser.error("a container name/ID or --stdin is required")

    inspector = Inspector(
        container=args.container,
        no_name=args.no_name,
        use_volume_id=args.use_volume_id,
        pretty=args.pretty,
        no_labels=args.no_labels,
    )

    if args.container:
        inspector.inspect()
    else:
        raw_json = sys.stdin.read()
        inspector.set_container_facts(raw_json)

    print(inspector.format_cli())


if __name__ == "__main__":
    main()
