/******************************************************************************
* File Name:   udp_server.c
*
* Description: This file contains declaration of task and functions related to
*              UDP server operation.
*
********************************************************************************
* Copyright 2020-2022, Cypress Semiconductor Corporation (an Infineon company) or
* an affiliate of Cypress Semiconductor Corporation.  All rights reserved.
*
* This software, including source code, documentation and related
* materials ("Software") is owned by Cypress Semiconductor Corporation
* or one of its affiliates ("Cypress") and is protected by and subject to
* worldwide patent protection (United States and foreign),
* United States copyright laws and international treaty provisions.
* Therefore, you may use this Software only as provided in the license
* agreement accompanying the software package from which you
* obtained this Software ("EULA").
* If no EULA applies, Cypress hereby grants you a personal, non-exclusive,
* non-transferable license to copy, modify, and compile the Software
* source code solely for use in connection with Cypress's
* integrated circuit products.  Any reproduction, modification, translation,
* compilation, or representation of this Software except as specified
* above is prohibited without the express written permission of Cypress.
*
* Disclaimer: THIS SOFTWARE IS PROVIDED AS-IS, WITH NO WARRANTY OF ANY KIND,
* EXPRESS OR IMPLIED, INCLUDING, BUT NOT LIMITED TO, NONINFRINGEMENT, IMPLIED
* WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE. Cypress
* reserves the right to make changes to the Software without notice. Cypress
* does not assume any liability arising out of the application or use of the
* Software or any product or circuit described in the Software. Cypress does
* not authorize its products for use in any products where a malfunction or
* failure of the Cypress product may reasonably be expected to result in
* significant property damage, injury or death ("High Risk Product"). By
* including Cypress's product in a High Risk Product, the manufacturer
* of such system or application assumes all risk of such use and in doing
* so agrees to indemnify Cypress against all liability.
*******************************************************************************/

/* Header file includes */
#include "cyhal.h"
#include "cybsp.h"
#include "cy_retarget_io.h"
#include <inttypes.h>

#include "rtos_artifacts.h"

/* Wi-Fi connection manager header files */
#include "cy_wcm.h"
#include "cy_wcm_error.h"

/* UDP server task header file. */
#include "udp_server.h"
#include "radar_task.h"

#include "wifi_config.h"

/*******************************************************************************
* Macros
********************************************************************************/
/* RTOS related macros for UDP server task. */
#define RTOS_TASK_TICKS_TO_WAIT                   (1000)

#define TASK_QUEUE_LENGTH     (3u)
/*******************************************************************************
* Function Prototypes
********************************************************************************/
static cy_rslt_t start_wifi_ap(void);
static cy_rslt_t create_tcp_server_socket(void);
static cy_rslt_t tcp_receive_handler(cy_socket_t socket_handle, void *arg);
static cy_rslt_t tcp_connect_request_handler(cy_socket_t socket_handle, void *arg);
static cy_rslt_t tcp_disconnect_handler(cy_socket_t socket_handle, void *arg);

/*******************************************************************************
* Global Variables
********************************************************************************/
/* Secure socket variables. */
cy_socket_sockaddr_t udp_server_addr, peer_addr;
cy_socket_t server_radar_data;
cy_socket_t active_tcp_client = CY_SOCKET_INVALID_HANDLE;

/* Semaphore used to protect message payload */
SemaphoreHandle_t sem_udp_payload = NULL;

char udp_msg_payload[MAX_UDP_RECV_BUFFER_SIZE];

char *sub_msg = udp_msg_payload;

/* Handle of the queue holding the commands for the subscriber task */
QueueHandle_t radar_data_queue;
QueueHandle_t radar_config_queue;
/*******************************************************************************
 * Function Name: udp_server_task
 *******************************************************************************
 * Summary:
 *  Task used to establish a connection to a remote UDP client.
 *
 * Parameters:
 *  void *args : Task parameter defined during task creation (unused)
 *
 * Return:
 *  void
 *
 *******************************************************************************/
void udp_server_task(void *arg)
{
    cy_rslt_t result;

    publisher_data_t *msg;

    /* Variable to store number of bytes sent over UDP socket. */
    uint32_t bytes_sent = 0;

    /* Initialize semaphore to protect payload */
    sem_udp_payload = xSemaphoreCreateMutex();
    if (sem_udp_payload == NULL)
    {
        printf(" 'sem_udp_payload' semaphore creation failed... Task suspend\n\n");
        CY_ASSERT(0);
    }

    /* Start Wi-Fi AP */
    if(start_wifi_ap() != CY_RSLT_SUCCESS )
    {
        printf("\n Failed to start Wi-Fi AP.\n");
        CY_ASSERT(0);
    }

    /* Secure Sockets initialization */
    result = cy_socket_init();
    if (result != CY_RSLT_SUCCESS)
    {
        printf("Secure Sockets initialization failed!\n");
        CY_ASSERT(0);
    }

    /* Create UDP Server*/
    result = create_tcp_server_socket();
    if (result != CY_RSLT_SUCCESS)
    {
        printf("UDP Server Socket creation failed. Error: %"PRIu32"\n", result);
        CY_ASSERT(0);
    }

    /* Create a message queue to communicate with other tasks and callbacks. */
    radar_data_queue = xQueueCreate(TASK_QUEUE_LENGTH, sizeof(publisher_data_t * ));
    if (radar_data_queue == NULL)
    {
        printf(" 'udp_server_task' queue creation failed... Task suspended\n\n");
        CY_ASSERT(0);
    }

    radar_config_queue = xQueueCreate(TASK_QUEUE_LENGTH, sizeof(sub_msg));
    if (radar_config_queue == NULL)
    {
        printf(" 'radar_config_queue' queue creation failed... Task suspended\n\n");
        CY_ASSERT(0);
    }


    if(pdPASS !=  xTaskCreate(radar_task, "radar_task", configMINIMAL_STACK_SIZE * 8, NULL, 5, &radar_task_handle))
    {
        printf("Failed to create radar data task!\n");
        CY_ASSERT(0);
    }

    while(true)
    {

        if (pdTRUE ==  xQueueReceive( radar_data_queue, &msg, ( TickType_t ) portMAX_DELAY ))
        {
            switch(msg->cmd)
            {
                case RADAR_DATA_COMMAND:
                {
                    uint8_t static_header[9];
                    uint32_t payload_length = msg->length - 6;
                    
                    static_header[0] = RADAR_DATA_COMMAND;
                    static_header[1] = (payload_length) & 0xFF;
                    static_header[2] = (payload_length >> 8) & 0xFF;
                    static_header[3] = (payload_length >> 16) & 0xFF;
                    static_header[4] = (payload_length >> 24) & 0xFF;
                    static_header[5] = msg->data[2]; // frame_num 0
                    static_header[6] = msg->data[3]; // frame_num 1
                    static_header[7] = msg->data[4]; // frame_num 2
                    static_header[8] = msg->data[5]; // frame_num 3

                    if (active_tcp_client != CY_SOCKET_INVALID_HANDLE) {
                        uint32_t bytes_sent = 0;
                        result = cy_socket_send(active_tcp_client, static_header, 9, CY_SOCKET_FLAGS_NONE, &bytes_sent);
                        if (result == CY_RSLT_SUCCESS) {
                            result = cy_socket_send(active_tcp_client, &msg->data[6], payload_length, CY_SOCKET_FLAGS_NONE, &bytes_sent);
                        }
                    }
                    
                    printf("Frame of %" PRIu32 " bytes sent to tcp client\n", msg->length);
                    break;
                }
            }
        }
      }
 }

/*******************************************************************************
 * Function Name: start_wifi_ap()
 *******************************************************************************
 * Summary:
 *  Starts a Wi-Fi Access Point using the user-configured credentials.
 *
 * Return:
 *   error
 *******************************************************************************/
cy_rslt_t start_wifi_ap(void)
{
    cy_rslt_t result;

    cy_wcm_config_t wifi_config = {
            .interface = CY_WCM_INTERFACE_TYPE_AP
    };

    cy_wcm_ap_config_t ap_config;
    cy_wcm_ip_address_t ip_address;

    /* Initialize Wi-Fi connection manager. */
    result = cy_wcm_init(&wifi_config);

    if (result != CY_RSLT_SUCCESS)
    {
        printf("Wi-Fi Connection Manager initialization failed!\n");
        return result;
    }
    printf("Wi-Fi Connection Manager initialized for AP mode.\n");

    /* Set the Wi-Fi AP SSID, password and security type. */
    memset(&ap_config, 0, sizeof(cy_wcm_ap_config_t));
    memcpy(ap_config.ap_credentials.SSID, WIFI_SSID, sizeof(WIFI_SSID));
    memcpy(ap_config.ap_credentials.password, WIFI_PASSWORD, sizeof(WIFI_PASSWORD));
    ap_config.ap_credentials.security = WIFI_SECURITY;
    ap_config.channel = 1;

    /* Set the IP address for the softAP */
    cy_wcm_set_ap_ip_setting(&ap_config.ip_settings, "192.168.4.1", "255.255.255.0", "192.168.4.1", CY_WCM_IP_VER_V4);

    /* Start the Wi-Fi AP. */
    result = cy_wcm_start_ap(&ap_config);

    if(result == CY_RSLT_SUCCESS)
    {
        printf("Successfully started Wi-Fi Access Point '%s'.\n", ap_config.ap_credentials.SSID);
        
        result = cy_wcm_get_ip_addr(CY_WCM_INTERFACE_TYPE_AP, &ip_address);
        if (result == CY_RSLT_SUCCESS)
        {
            printf("AP IP Address: %d.%d.%d.%d\n", (uint8)ip_address.ip.v4,
                    (uint8)(ip_address.ip.v4 >> 8), (uint8)(ip_address.ip.v4 >> 16),
                    (uint8)(ip_address.ip.v4 >> 24));

            /* IP address and UDP port number of the UDP server */
            udp_server_addr.ip_address.ip.v4 = ip_address.ip.v4;
            udp_server_addr.ip_address.version = CY_SOCKET_IP_VER_V4;
            udp_server_addr.port = UDP_SERVER_PORT;
        }
        else
        {
            printf("Failed to get AP IP address.\n");
        }
        
        return result;
    }

    printf("Failed to start Wi-Fi Access Point with error code %d.\n", (int)result);

    return result;
}


/*******************************************************************************
 * Function Name: create_tcp_server_socket
 *******************************************************************************
 * Summary:
 *  Function to create a socket and set the socket options.
 *
 *  Return:
 *   error
 *
 *******************************************************************************/
cy_rslt_t create_tcp_server_socket(void)
{
    cy_rslt_t result;

    /* Variable used to set socket options. */
    cy_socket_opt_callback_t connect_request_option = {
            .callback = tcp_connect_request_handler,
            .arg = NULL
    };

    /* Create a TCP server socket. */
    result = cy_socket_create(CY_SOCKET_DOMAIN_AF_INET, CY_SOCKET_TYPE_STREAM, CY_SOCKET_IPPROTO_TCP, &server_radar_data);
    if (result != CY_RSLT_SUCCESS)
    {
        return result;
    }

    /* Register the callback function to handle connections. */
    result = cy_socket_setsockopt(server_radar_data, CY_SOCKET_SOL_SOCKET,
            CY_SOCKET_SO_CONNECT_REQUEST_CALLBACK,
            &connect_request_option, sizeof(cy_socket_opt_callback_t));
    if (result != CY_RSLT_SUCCESS)
    {
        return result;
    }

    /* Bind the TCP socket created to Server IP address and port. */
    result = cy_socket_bind(server_radar_data, &udp_server_addr, sizeof(udp_server_addr));
    if (result == CY_RSLT_SUCCESS)
    {
         printf("Socket bound to port: %d\n", udp_server_addr.port);
    }
    else
    {
        return result;
    }

    result = cy_socket_listen(server_radar_data, UDP_SERVER_MAX_PENDING_CONNECTIONS);
    if (result == CY_RSLT_SUCCESS)
    {
         printf("Socket listening for connections\n");
    }

    return result;
}

static cy_rslt_t tcp_connect_request_handler(cy_socket_t socket_handle, void *arg)
{
    cy_rslt_t result;
    cy_socket_t new_socket;
    uint32_t peer_addr_len = sizeof(peer_addr);

    result = cy_socket_accept(socket_handle, &peer_addr, &peer_addr_len, &new_socket);
    if (result == CY_RSLT_SUCCESS) {
        if (active_tcp_client != CY_SOCKET_INVALID_HANDLE) {
            cy_socket_disconnect(active_tcp_client, 0);
            cy_socket_delete(active_tcp_client);
            active_tcp_client = CY_SOCKET_INVALID_HANDLE;
        }

        cy_socket_opt_callback_t recv_opt = {
            .callback = tcp_receive_handler,
            .arg = NULL
        };
        cy_socket_setsockopt(new_socket, CY_SOCKET_SOL_SOCKET, CY_SOCKET_SO_RECEIVE_CALLBACK, &recv_opt, sizeof(recv_opt));
        
        cy_socket_opt_callback_t disc_opt = {
            .callback = tcp_disconnect_handler,
            .arg = NULL
        };
        cy_socket_setsockopt(new_socket, CY_SOCKET_SOL_SOCKET, CY_SOCKET_SO_DISCONNECT_CALLBACK, &disc_opt, sizeof(disc_opt));

        active_tcp_client = new_socket;
        printf("New client connected\n");
    }
    return result;
}

static cy_rslt_t tcp_disconnect_handler(cy_socket_t socket_handle, void *arg)
{
    printf("Client disconnected\n");
    cy_socket_disconnect(socket_handle, 0);
    cy_socket_delete(socket_handle);
    if (socket_handle == active_tcp_client) {
        active_tcp_client = CY_SOCKET_INVALID_HANDLE;
    }
    return CY_RSLT_SUCCESS;
}

static cy_rslt_t tcp_receive_handler(cy_socket_t socket_handle, void *arg)
{
    cy_rslt_t result;
    uint32_t bytes_received = 0;

    if (xSemaphoreTake(sem_udp_payload, portMAX_DELAY) == pdTRUE)
    {
        result = cy_socket_recv(socket_handle, udp_msg_payload, MAX_UDP_RECV_BUFFER_SIZE, CY_SOCKET_FLAGS_NONE, &bytes_received);
        if (result == CY_RSLT_SUCCESS && bytes_received > 0)
        {
            printf("message received %s\n", udp_msg_payload);
            udp_msg_payload[bytes_received] = '\0';
            xQueueSend( radar_config_queue, ( void * ) &sub_msg, ( TickType_t ) 0 );
        }
        else if (result != CY_RSLT_SUCCESS)
        {
            printf("Failed to receive message from client. Error: %lu\n", result);
        }
        xSemaphoreGive(sem_udp_payload);
    }
    else
    {
        result = 0;
    }

    return result;
}



/* [] END OF FILE */

