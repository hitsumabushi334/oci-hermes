output "public_ip" {
  description = "Public IP of the Hermes instance."
  value       = oci_core_instance.hermes.public_ip
}

output "ssh_command" {
  description = "SSH command template."
  value       = "ssh ubuntu@${oci_core_instance.hermes.public_ip}"
}

output "next_step" {
  description = "The next deployment action."
  value       = "Copy gateway.env and Google credentials, install Hermes in /opt/hermes/venv, then run deployment/oci/install.sh."
}
