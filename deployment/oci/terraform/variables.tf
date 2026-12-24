variable "tenancy_ocid" {
  type        = string
  description = "OCI tenancy OCID."
}

variable "user_ocid" {
  type        = string
  description = "OCI API user OCID."
}

variable "fingerprint" {
  type        = string
  description = "OCI API key fingerprint."
}

variable "private_key_path" {
  type        = string
  description = "Path to the OCI API private key."
}

variable "region" {
  type        = string
  description = "OCI region, for example ap-tokyo-1."
}

variable "compartment_ocid" {
  type        = string
  description = "Compartment where VCN and instance are created."
}

variable "source_image_ocid" {
  type        = string
  description = "Ubuntu ARM64 image OCID for the selected region."
}

variable "ssh_public_key" {
  type        = string
  description = "SSH public key installed in the instance."
}

variable "ssh_cidr" {
  type        = string
  description = "CIDR allowed to SSH to the instance. Use your fixed IP/32."
}

variable "availability_domain" {
  type        = string
  description = "Optional exact AD name; empty selects the first AD."
  default     = ""
}

variable "vcn_cidr" {
  type        = string
  description = "VCN CIDR."
  default     = "10.42.0.0/16"
}

variable "subnet_cidr" {
  type        = string
  description = "Public subnet CIDR."
  default     = "10.42.10.0/24"
}

variable "ocpus" {
  type        = number
  description = "A1 Flex OCPUs."
  default     = 1
}

variable "memory_in_gbs" {
  type        = number
  description = "A1 Flex memory in GB."
  default     = 6
}

variable "wiki_subnet_cidr" {
  type        = string
  description = "Private Wiki subnet CIDR (inside vcn_cidr, disjoint from subnet_cidr)."
  default     = "10.42.20.0/24"
}

variable "boot_volume_size_in_gbs" {
  type        = number
  description = "Boot volume size in GB."
  default     = 50
}

variable "repository_url" {
  type        = string
  description = "Optional Git URL for bootstrap checkout; leave empty for manual copy."
  default     = ""
}

variable "repository_ref" {
  type        = string
  description = "Git ref used by bootstrap checkout."
  default     = "main"
}
