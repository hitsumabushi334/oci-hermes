terraform {
  required_version = ">= 1.5.0"

  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 6.0"
    }
  }
}

provider "oci" {
  tenancy_ocid     = var.tenancy_ocid
  user_ocid        = var.user_ocid
  fingerprint      = var.fingerprint
  private_key_path = var.private_key_path
  region           = var.region
}

data "oci_identity_availability_domains" "available" {
  compartment_id = var.tenancy_ocid
}

locals {
  availability_domain = var.availability_domain != "" ? var.availability_domain : data.oci_identity_availability_domains.available.availability_domains[0].name
  repository_url_b64  = base64encode(var.repository_url)
  repository_ref_b64  = base64encode(var.repository_ref)
  user_data = base64encode(
    replace(
      replace(
        file("${path.module}/../bootstrap.sh"),
        "__REPOSITORY_URL_B64__",
        local.repository_url_b64,
      ),
      "__REPOSITORY_REF_B64__",
      local.repository_ref_b64,
    )
  )
}

resource "oci_core_vcn" "hermes" {
  compartment_id = var.compartment_ocid
  cidr_blocks    = [var.vcn_cidr]
  display_name   = "hermes-secretary-vcn"
  dns_label      = "hermes"
}

resource "oci_core_internet_gateway" "hermes" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.hermes.id
  display_name   = "hermes-secretary-igw"
}

resource "oci_core_route_table" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.hermes.id
  display_name   = "hermes-secretary-public-routes"

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.hermes.id
  }
}

resource "oci_core_security_list" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.hermes.id
  display_name   = "hermes-secretary-ssh-only"

  ingress_security_rules {
    protocol    = "6"
    source      = var.ssh_cidr
    source_type = "CIDR_BLOCK"
    tcp_options {
      min = 22
      max = 22
    }
  }

  egress_security_rules {
    protocol    = "all"
    destination = "0.0.0.0/0"
  }
}

resource "oci_core_subnet" "public" {
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.hermes.id
  cidr_block                 = var.subnet_cidr
  display_name               = "hermes-secretary-public-subnet"
  dns_label                  = "public"
  route_table_id             = oci_core_route_table.public.id
  security_list_ids          = [oci_core_security_list.public.id]
  prohibit_public_ip_on_vnic = false
}

resource "oci_core_instance" "hermes" {
  availability_domain = local.availability_domain
  compartment_id      = var.compartment_ocid
  display_name        = "hermes-secretary"
  shape               = "VM.Standard.A1.Flex"

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_in_gbs
  }

  source_details {
    source_type             = "image"
    source_id               = var.source_image_ocid
    boot_volume_size_in_gbs = var.boot_volume_size_in_gbs
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.public.id
    assign_public_ip = true
    hostname_label   = "hermes"
  }

  metadata = {
    ssh_authorized_keys = var.ssh_public_key
    user_data           = local.user_data
  }
}

resource "oci_core_nat_gateway" "wiki" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.hermes.id
  display_name   = "hermes-wiki-nat"
}

resource "oci_core_route_table" "wiki" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.hermes.id
  display_name   = "hermes-wiki-private-routes"

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_nat_gateway.wiki.id
  }
}

resource "oci_core_security_list" "wiki" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.hermes.id
  display_name   = "hermes-wiki-private"

  dynamic "ingress_security_rules" {
    for_each = toset(["22", "443"])
    content {
      protocol    = "6"
      source      = "${oci_core_instance.hermes.private_ip}/32"
      source_type = "CIDR_BLOCK"
      tcp_options {
        min = tonumber(ingress_security_rules.value)
        max = tonumber(ingress_security_rules.value)
      }
    }
  }

  egress_security_rules {
    protocol    = "6"
    destination = "0.0.0.0/0"
    tcp_options {
      min = 443
      max = 443
    }
  }
}

resource "oci_core_subnet" "wiki" {
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.hermes.id
  cidr_block                 = var.wiki_subnet_cidr
  display_name               = "hermes-wiki-private-subnet"
  dns_label                  = "wiki"
  route_table_id             = oci_core_route_table.wiki.id
  security_list_ids          = [oci_core_security_list.wiki.id]
  prohibit_public_ip_on_vnic = true
}

resource "oci_core_instance" "wiki" {
  availability_domain = local.availability_domain
  compartment_id      = var.compartment_ocid
  display_name        = "hermes-wiki"
  shape               = "VM.Standard.A1.Flex"

  shape_config {
    ocpus         = 1
    memory_in_gbs = 6
  }

  source_details {
    source_type             = "image"
    source_id               = var.source_image_ocid
    boot_volume_size_in_gbs = var.boot_volume_size_in_gbs
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.wiki.id
    assign_public_ip = false
    hostname_label   = "wiki"
  }

  metadata = {
    ssh_authorized_keys = var.ssh_public_key
  }
}
