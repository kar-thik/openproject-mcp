# Only run inside the disposable container created by scripts/live_smoke.py.
require "json"
require "securerandom"

admin = User.find_by!(login: "admin")
User.current = admin
if defined?(Setting::WorkPackageMultipleVersions)
  Setting.work_package_multiple_versions = ENV.fetch("OP_SMOKE_VERSION_MODE", "multiple") != "single"
end
project = Project.new(name: "MCP smoke", identifier: "mcp-smoke", public: false)
project.workspace_type = "project" if project.respond_to?(:workspace_type=)
project.save!
type = Type.where(is_milestone: false).first!
if project.respond_to?(:types=)
  project.types = [type]
else
  # OpenProject 18 stores the active variant on the project/type association.
  project.project_types.find_or_create_by!(type: type)
end
project.enabled_module_names = %w[work_package_tracking meetings time_tracking]
project.save!
field = WorkPackageCustomField.create!(name: "Smoke marker", field_format: "string", is_for_all: true)
if project.respond_to?(:work_package_custom_fields)
  type.custom_fields << field
  project.work_package_custom_fields << field unless project.work_package_custom_fields.include?(field)
else
  # The variant's form controls field placement on OpenProject 18.
  variant = project.type_variant(type)
  variant.custom_field_ids = variant.custom_field_ids | [field.id]
end
# A project attribute (project custom field), enabled for the smoke project.
project_field_attrs = { name: "Smoke attribute", field_format: "string" }
if defined?(ProjectCustomFieldSection)
  section = ProjectCustomFieldSection.first || ProjectCustomFieldSection.create!(name: "Smoke section")
  project_field_attrs[:custom_field_section_id] = section.id
end
project_field = ProjectCustomField.create!(**project_field_attrs)
if defined?(ProjectCustomFieldProjectMapping)
  ProjectCustomFieldProjectMapping.find_or_create_by!(project_id: project.id, custom_field_id: project_field.id)
end
# A multi-value list attribute, to check how clearing one behaves on the wire.
multi_field = ProjectCustomField.create!(
  **project_field_attrs, name: "Smoke tags", field_format: "list", multi_value: true,
  possible_values: %w[Red Blue]
)
if defined?(ProjectCustomFieldProjectMapping)
  ProjectCustomFieldProjectMapping.find_or_create_by!(project_id: project.id, custom_field_id: multi_field.id)
end
versions = ["Smoke release A", "Smoke release B"].map do |name|
  Version.create!(project: project, name: name).id
end
outsider = User.create!(login: "mcp-outsider", firstname: "Smoke", lastname: "Outsider",
                        mail: "mcp-outsider@example.invalid", password: SecureRandom.hex(24) + "aA1!", status: 1)
# Read freshly generated plaintext; the database value is hashed on supported versions.
def api_token_for(user)
  token = Token::API.create!(user: user)
  token.respond_to?(:plain_value) ? token.plain_value : token.value
end
admin_token = api_token_for(admin)
outsider_token = api_token_for(outsider)
puts "MCP_SMOKE_FIXTURE=" + {
  project_id: project.id, type_id: type.id, version_ids: versions,
  custom_field: "customField#{field.id}", admin_token: admin_token,
  project_attribute: "customField#{project_field.id}",
  project_multi_attribute: "customField#{multi_field.id}",
  multiple_versions: !!(defined?(Setting::WorkPackageMultipleVersions) && Setting::WorkPackageMultipleVersions.active?),
  outsider_token: outsider_token, core_version: OpenProject::VERSION.to_s
}.to_json
