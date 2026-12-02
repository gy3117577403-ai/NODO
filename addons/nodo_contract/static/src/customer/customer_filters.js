import { Component, onWillStart, t, useProps } from "@odoo/owl";
import { Domain } from "@web/core/domain";
import { useBus, useService } from "@web/core/utils/hooks";
import { SearchModel } from "@web/search/search_model";
import { render } from "@web/owl2/utils";

export const CUSTOMER_STATUS_FILTERS = ["cooperating", "following"];
export const CUSTOMER_QUICK_FILTERS = ["key_customers", "my_customers", "pending_followup"];
const MORE_GROUPS = [
    { label: "客户类型", names: ["company_customers", "individual_customers"] },
    { label: "跟进时间", names: ["followup_overdue", "followup_today", "followup_week", "followup_unscheduled"] },
    { label: "报价与签约", names: ["quotes_unissued", "quotes_issued", "agreements_pending", "agreements_signed"] },
    { label: "成交记录", names: ["deals_this_year", "deals_recent"] },
];
const LOCATION_FIELDS = ["user_id", "state_id", "city"];

export class CustomerDirectorySearchModel extends SearchModel {
    get context() {
        const context = super.context;
        const groups = this.facets.filter((facet) => facet.domain);
        const statusGroupId = this.directoryItems(CUSTOMER_STATUS_FILTERS)[0]?.groupId;
        const base = new Domain(this.globalDomain || []).toList(this.domainEvalContext);
        const otherGroups = groups.filter((group) => group.groupId !== statusGroupId);
        return {
            ...context,
            nodo_customer_filter_scope: {
                base,
                filtered: groups.length > 0,
                without_status: otherGroups.length === groups.length ? null : Domain.and([
                    base, ...otherGroups.map((group) => group.domain),
                ]).toList(this.domainEvalContext),
            },
        };
    }

    directoryItems(names) {
        const items = this.getSearchItems((item) => item.type === "filter" && names.includes(item.name));
        return names.map((name) => items.find((item) => item.name === name)).filter(Boolean);
    }

    toggleSearchItem(id) {
        const item = this.searchItems[id];
        if (CUSTOMER_STATUS_FILTERS.includes(item?.name) && !this.query.some((entry) => entry.searchItemId === id)) {
            this.replaceDirectoryGroup(item.groupId, () => super.toggleSearchItem(id));
            return;
        }
        return super.toggleSearchItem(id);
    }

    replaceDirectoryGroup(groupId, activate) {
        const wasBlocked = this.blockNotification;
        this.blockNotification = true;
        try {
            this.deactivateGroup(groupId);
        } finally {
            this.blockNotification = wasBlocked;
        }
        activate();
    }

    get directoryFields() {
        return this.getSearchItems((item) => item.type === "field" && LOCATION_FIELDS.includes(item.fieldName));
    }

    get directoryMoreCount() {
        const optionNames = MORE_GROUPS.flatMap((group) => group.names);
        return [...this.directoryItems(optionNames), ...this.directoryFields].filter((item) => item.isActive).length;
    }
}

export class CustomerMoreFilters extends Component {
    static template = "nodo_contract.CustomerMoreFilters";
    props = useProps({ search: t.any(), close: t.function() });

    setup() {
        const orm = useService("orm");
        const search = this.props.search;
        useBus(search, "update", () => render(this));
        onWillStart(async () => {
            const context = search.context;
            this.options = await orm.call("res.partner", "get_nodo_customer_filter_options", [
                context.nodo_customer_filter_scope.base,
            ], { context });
        });
    }

    get groups() {
        return MORE_GROUPS.map((group) => ({ ...group, items: this.props.search.directoryItems(group.names) }))
            .filter((group) => group.items.length);
    }

    get selectors() {
        const { owners, states, cities } = this.options;
        const fields = this.props.search.directoryFields;
        return [
            { name: "user_id", label: "负责人", choices: [[false, "未分配"], ...owners] },
            { name: "state_id", label: "省份", choices: states },
            { name: "city", label: "城市", choices: cities.map((city) => [city, city]) },
        ].filter((selector) => fields.some((field) => field.fieldName === selector.name)).map((selector) => ({
            ...selector,
            active: fields.find((field) => field.fieldName === selector.name).autocompleteValues,
        }));
    }

    selectField(selector, index) {
        const search = this.props.search;
        const field = search.directoryFields.find((item) => item.fieldName === selector.name);
        const choice = selector.choices[Number(index) - 1];
        if (!choice) {
            search.deactivateGroup(field.groupId);
            return;
        }
        const [value, label] = choice;
        search.replaceDirectoryGroup(field.groupId, () => search.addAutoCompletionValues(field.id, { value, label, operator: "=" }));
    }

    selectOption(item) {
        const search = this.props.search;
        if (item.isActive) {
            search.toggleSearchItem(item.id);
        } else {
            search.replaceDirectoryGroup(item.groupId, () => search.toggleSearchItem(item.id));
        }
    }
}
